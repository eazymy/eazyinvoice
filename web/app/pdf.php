<?php
// Draws a document spec (docs.php) as an A4 PDF. Same layout as render_doc_pdf() in eazy_invoice.py.
defined('EZ_ROOT') || exit;
require __DIR__ . '/lib/tfpdf/ttfonts.php';
require __DIR__ . '/lib/tfpdf/tfpdf.php';

final class DocPdf extends tFPDF
{
    private const PAD = 1.0;  // space left and right inside a text box
    private int $alphaObj = 0;

    public function __construct(bool $cjk)
    {
        parent::__construct('P', 'mm', 'A4');
        $this->SetAutoPageBreak(false);
        $f = $cjk ? 'cjk' : 'latin';
        $this->AddFont('ui', '', "$f.ttf", true);
        $this->AddFont('ui', 'B', "$f-bold.ttf", true);
    }

    public function Error($msg)
    {
        throw new RuntimeException($msg);
    }

    private function font(float $size, bool $bold): void
    {
        $this->SetFont('ui', $bold ? 'B' : '', $size);
    }

    /** Size of the text, letter-spacing (mm between letters) included. */
    public function width(string $t, float $size, bool $bold, float $spacing = 0): float
    {
        $this->font($size, $bold);
        return $this->GetStringWidth($t) + $spacing * mb_strlen($t) / $this->k;
    }

    /** One line of text in a box; $spacing is in points, like in fpdf2. */
    public function line1(float $x, float $y, float $w, float $h, string $t, float $size, bool $bold, array $rgb, string $align = 'L', float $spacing = 0): void
    {
        if ($t === '') {
            return;
        }
        $tw = $this->width($t, $size, $bold, $spacing);
        $x += match ($align) {
            'R' => $w - self::PAD - $tw,
            'C' => ($w - $tw) / 2,
            default => self::PAD,
        };
        foreach ($this->UTF8StringToArray($t) as $u) {
            $this->CurrentFont['subset'][$u] = $u;
        }
        $this->_out(sprintf('q %.3F %.3F %.3F rg BT /F%d %.2F Tf %.3F Tc %.2F %.2F Td (%s) Tj ET Q', $rgb[0] / 255, $rgb[1] / 255, $rgb[2] / 255,
            $this->CurrentFont['i'], $size, $spacing, $x * $this->k, ($this->h - ($y + .5 * $h + .3 * $size / $this->k)) * $this->k,
            $this->_escape($this->UTF8ToUTF16BE($t, false))));
    }

    /** Break text into lines: at spaces, between Chinese characters, or inside a word that is too long. */
    public function wrap(string $text, float $w, float $size, bool $bold): array
    {
        $this->font($size, $bold);
        $max = $w - 2 * self::PAD + 0.001;
        $out = [];
        foreach (explode("\n", $text) as $para) {
            // pieces that must stay together: a word with the space after it, or one Chinese character with its closing punctuation
            preg_match_all('/[\x{2E80}-\x{FFEF}][、。，．：；！？）」』】〉》％]*|[^\s\x{2E80}-\x{FFEF}]+\s*|\s+/u', $para, $m);
            $line = '';
            foreach ($m[0] as $piece) {
                if ($line !== '' && $this->GetStringWidth(rtrim($line . $piece)) > $max) {
                    $out[] = rtrim($line);
                    $line = '';
                    $piece = ltrim($piece);
                }
                while (mb_strlen($piece) > 1 && $this->GetStringWidth(rtrim($piece)) > $max) {
                    $n = 1;
                    while ($this->GetStringWidth(mb_substr($piece, 0, $n + 1)) <= $max) {
                        $n++;
                    }
                    $out[] = mb_substr($piece, 0, $n);
                    $piece = mb_substr($piece, $n);
                }
                $line .= $piece;
            }
            $out[] = rtrim($line);
        }
        return $out;
    }

    private static function color(array $c, string $op): string
    {
        return sprintf('%.3F %.3F %.3F %s', $c[0] / 255, $c[1] / 255, $c[2] / 255, $op);
    }

    /** Rectangle with round corners: filled ($lw = 0) or outlined. */
    public function box(float $x, float $y, float $w, float $h, float $r, array $rgb, float $lw = 0): void
    {
        $k = $this->k;
        $r = min($r, $w / 2, $h / 2);
        $c = $r * 0.4477;  // distance of the curve's control point from the corner
        $p = fn(float ...$v) => implode(' ', array_map(fn($i) => sprintf('%.2F', $i % 2 ? ($this->h - $v[$i]) * $k : $v[$i] * $k), array_keys($v)));
        [$x2, $y2] = [$x + $w, $y + $h];
        $path = $r <= 0 ? $p($x, $y) . ' m ' . $p($x2, $y) . ' l ' . $p($x2, $y2) . ' l ' . $p($x, $y2) . ' l'
            : $p($x + $r, $y) . ' m ' . $p($x2 - $r, $y) . ' l ' . $p($x2 - $c, $y, $x2, $y + $c, $x2, $y + $r) . ' c '
            . $p($x2, $y2 - $r) . ' l ' . $p($x2, $y2 - $c, $x2 - $c, $y2, $x2 - $r, $y2) . ' c '
            . $p($x + $r, $y2) . ' l ' . $p($x + $c, $y2, $x, $y2 - $c, $x, $y2 - $r) . ' c '
            . $p($x, $y + $r) . ' l ' . $p($x, $y + $c, $x + $c, $y, $x + $r, $y) . ' c';
        $this->_out('q ' . self::color($rgb, $lw ? 'RG' : 'rg') . ($lw ? sprintf(' %.2F w', $lw * $k) : '') . " $path h " . ($lw ? 'S' : 'f') . ' Q');
    }

    public function rule(float $x1, float $y1, float $x2, float $y2, array $rgb, float $lw): void
    {
        $k = $this->k;
        $this->_out(sprintf('q %s %.2F w %.2F %.2F m %.2F %.2F l S Q', self::color($rgb, 'RG'), $lw * $k, $x1 * $k, ($this->h - $y1) * $k, $x2 * $k, ($this->h - $y2) * $k));
    }

    /** Draw faintly and turned around a point. */
    public function faint(float $deg, float $x, float $y, callable $draw): void
    {
        $a = deg2rad($deg);
        [$cx, $cy] = [$x * $this->k, ($this->h - $y) * $this->k];
        $this->_out(sprintf('q /GS1 gs %.5F %.5F %.5F %.5F %.2F %.2F cm 1 0 0 1 %.2F %.2F cm', cos($a), sin($a), -sin($a), cos($a), $cx, $cy, -$cx, -$cy));
        $draw();
        $this->_out('Q');
        $this->alphaObj = 1;
    }

    /** Page numbers, once the number of pages is known. */
    public function footers(string $text, array $rgb): void
    {
        $n = $this->page;
        for ($p = 1; $p <= $n; $p++) {
            $this->page = $p;
            $this->line1(10, 285, 190, 4, $text, 8, false, $rgb, 'C');
            $this->line1(16, 285, 178, 4, "$p / $n", 8, false, $rgb, 'R');
        }
        $this->page = $n;
    }

    protected function _putimages()
    {
        if ($this->alphaObj) {
            $this->_newobj();
            $this->_put('<</Type /ExtGState /ca 0.12 /CA 0.12>>');
            $this->_put('endobj');
            $this->alphaObj = $this->n;
        }
        parent::_putimages();
    }

    protected function _putresourcedict()
    {
        parent::_putresourcedict();
        if ($this->alphaObj) {
            $this->_put("/ExtGState <</GS1 {$this->alphaObj} 0 R>>");
        }
    }
}

/** Text the PDF fonts can show: no control characters, no emoji. */
function pdf_text(mixed $t): string
{
    $t = mb_scrub((string)$t, 'UTF-8');
    return preg_replace(['/\t/', '/[\x00-\x09\x0b-\x1f\x{200b}-\x{200f}\x{fe00}-\x{fe0f}\x{feff}]|[\x{10000}-\x{10ffff}]/u'], ['    ', ''], $t);
}

function render_pdf(array $spec, array $s): string
{
    array_walk_recursive($spec, function (&$v) {
        $v = is_string($v) ? pdf_text($v) : $v;
    });
    $S = array_map('pdf_text', array_diff_key($s, ['logo' => 1]));
    $accent = rgb(accent($s));
    $soft = soft($accent);
    $style = doc_style($s);
    $WHITE = [255, 255, 255];
    [$INK, $TXT, $SLATE, $MUTED, $FAINT, $LINE] = [[15, 23, 42], [30, 41, 59], [71, 85, 105], [100, 116, 139], [148, 163, 184], [226, 232, 240]];
    $cust = $spec['party'] + ['name' => ''];
    $custMeta = customer_meta_text($spec['party'], $S);
    $metaText = company_meta_text($S);
    $sigLines = $spec['signatures'] ? [T($S, 'sig_line'), T($S, 'Date:')] : [];
    $footer = join_lines([$S['company_name'], $S['company_email'], $S['company_phone']], ' · ');

    $all = json_encode([$spec, $custMeta, $metaText, $sigLines, $footer], JSON_UNESCAPED_UNICODE);
    $pdf = new DocPdf((bool)preg_match('/[\x{2E80}-\x{FFFF}]/u', $all));
    $pdf->SetTitle($spec['file_title'], true);
    $pdf->SetAuthor($S['company_name'] ?: 'Eazy Invoice', true);
    $pdf->SetCreator('Eazy Invoice');

    $lh = fn(float $size, float $k = 1.35) => $size * 0.3528 * $k;
    $cell = function ($x, $y, $w, $t, $size, $bold = false, $color = null, $align = 'L', $sp = 0) use ($pdf, $lh, $TXT) {
        $pdf->line1($x, $y, $w, $lh($size), (string)$t, $size, $bold, $color ?? $TXT, $align, $sp);
    };
    $height = fn($w, $t, $size, $bold, $k) => (string)$t === '' ? 0 : count($pdf->wrap($t, $w, $size, $bold)) * $lh($size, $k);
    $multi = function ($x, $y, $w, $t, $size, $bold, $color, $k) use ($pdf, $lh) {
        if ((string)$t === '') {
            return 0;
        }
        $h = $lh($size, $k);
        $lines = $pdf->wrap($t, $w, $size, $bold);
        foreach ($lines as $i => $line) {
            $pdf->line1($x, $y + $i * $h, $w, $h, $line, $size, $bold, $color);
        }
        return count($lines) * $h;
    };
    $zh = doc_lang($s) === 'zh';  // Chinese labels read better a little larger and without letter-spacing
    $label = fn($x, $y, $t, $w = 60, $align = 'L', $color = null) => $cell($x, $y, $w, mb_strtoupper($t), $zh ? 7.8 : 6.8, true, $color ?? $MUTED, $align, $zh ? 0.2 : 0.7);

    [$L, $R, $BOTTOM] = [16.0, 194.0, 277.0];
    $W = $R - $L;
    $newPage = function () use ($pdf, $style, $accent) {
        $pdf->AddPage();
        if ($style !== 'minimal') {
            $pdf->box(0, 0, 210, 1.8, 0, $accent);
        }
        return 16.0;
    };

    $pdf->AddPage();
    if ($spec['stamp']) {  // faint turned stamp, drawn first so everything sits on top of it
        $col = $spec['stamp_kind'] === 'paid' ? [22, 163, 74] : [220, 38, 38];
        $pdf->faint(16, 105, 128, function () use ($pdf, $spec, $col) {
            $tw = $pdf->width($spec['stamp'], 70, true, 4);
            $pdf->box(105 - $tw / 2 - 9, 113, $tw + 18, 30, 6, $col, 2.4);
            $pdf->line1(105 - $tw / 2 - 2, 115.5, $tw + 4, 25, $spec['stamp'], 70, true, $col, 'C', 4);
        });
    }
    if ($style === 'classic') {
        $pdf->box(0, 0, 210, 1.8, 0, $accent);
    }

    // ---- header (bold: on a full-width band of the accent colour)
    $y = 16.0;
    $logo = logo_file($s['logo']);
    try {
        $title = $spec['title'];
        $long = mb_strlen($title) > 9;
        $headW = $W - ($long ? 100 : 70);
        $band = $style === 'bold';
        [$nameC, $metaC, $titleC, $noC] = $band ? [$WHITE, array_map(fn($c) => (int)($c + (255 - $c) * 0.82), $accent), $WHITE, $WHITE]
            : [$INK, $MUTED, $style === 'minimal' ? $INK : $accent, $SLATE];
        $yr = $y + 16 + ($spec['badge'] ? 6 : 0);
        if ($band) {
            $leftH = ($logo ? $logo[2] + 3 : 0) + $height($headW, $S['company_name'], 13, true, 1.25)
                + ($metaText !== '' ? 0.5 + $height($headW, $metaText, 8.5, false, 1.4) : 0);
            $bandH = max($y + $leftH, $yr) + 7;
            $pdf->box(0, 0, 210, $bandH, 0, $accent);
        }
        $yl = $y;
        if ($logo) {
            if ($band) {
                $pdf->box($L - 2, $yl - 1.5, $logo[1] + 4, $logo[2] + 3, 2, $WHITE);
            }
            $pdf->Image($logo[0], $L, $y, $logo[1], $logo[2], $logo[3]);
            $yl += $logo[2] + 3;
        }
    } finally {
        $logo && @unlink($logo[0]);
    }
    $yl += $multi($L, $yl, $headW, $S['company_name'], 13, true, $nameC, 1.25);
    $yl += $multi($L, $yl + 0.5, $headW, $metaText, 8.5, false, $metaC, 1.4);
    $cell($L, $y - 1, $W, $title, $long ? 19 : 24, true, $titleC, 'R', $long ? 1.6 : 2.6);
    $cell($L, $y + 10.5, $W, "# {$spec['number']}", 10, true, $noC, 'R');
    $yr = $y + 16;
    if ($spec['badge']) {
        $tw = $pdf->width($spec['badge'], 6.8, true, 0.7) + 7;
        $pdf->box($R - $tw, $yr + 0.5, $tw, 4.6, 2.3, $band ? $WHITE : [203, 213, 225], 0.25);
        $pdf->line1($R - $tw, $yr + 0.5, $tw, 4.6, $spec['badge'], 6.8, true, $band ? $WHITE : $MUTED, 'C', 0.7);
        $yr += 6;
    }
    $y = $band ? $bandH + 8 : max($yl, $yr) + 7;

    // ---- party / facts panel
    $pad = 6.0;
    $px = $style === 'minimal' ? 0.0 : $pad;
    $lw = $W * 0.55 - $pad;
    $rx = $L + $W * 0.58;
    $leftH = 5 + $height($lw, $cust['name'], 11, true, 1.3) + ($custMeta !== '' ? 1 + $height($lw, $custMeta, 9, false, 1.4) : 0);
    $panelH = max($leftH, $spec['big'] ? 30 : 12) + $pad * 2;
    if ($style === 'minimal') {
        $pdf->rule($L, $y, $R, $y, $LINE, 0.25);
        $pdf->rule($L, $y + $panelH, $R, $y + $panelH, $LINE, 0.25);
    } else {
        $pdf->box($L, $y, $W, $panelH, 3.5, $soft);
    }
    $py = $y + $pad;
    $label($L + $px, $py, $spec['party_label']);
    $ny = $py + 5 + $multi($L + $px, $py + 5, $lw, $cust['name'], 11, true, $INK, 1.3);
    $multi($L + $px, $ny + 1, $lw, $custMeta, 9, false, $SLATE, 1.4);
    $cw = ($R - $px - $rx) / 2;
    foreach ($spec['facts'] as $i => [$fl, $fv]) {
        $label($rx + $i * $cw, $py, $fl);
        $cell($rx + $i * $cw, $py + 4.5, $cw, $fv, 10, true, $INK);
    }
    if ($spec['big']) {
        $label($rx, $py + 13, $spec['big'][0]);
        $cell($rx, $py + 17.5, $R - $px - $rx, $spec['big'][1], 17, true, $accent);
    }
    $y += $panelH + 8;

    // ---- line items
    $cols = $spec['columns'];
    $flex = $W - array_sum(array_column($cols, 1));
    $xs = $widths = [];
    $x = $L;
    foreach ($cols as $i => $c) {
        $xs[$i] = $x;
        $widths[$i] = $c[1] ?? $flex;
        $x += $widths[$i];
        $di = $c[1] === null ? $i : ($di ?? 0);
    }
    $tableHead = function (float $y) use ($pdf, $cols, $xs, $widths, $di, $label, $style, $accent, $MUTED, $WHITE, $INK, $L, $R, $W) {
        $bold = $style === 'bold';
        if ($bold) {
            $pdf->box($L, $y - 2.2, $W, 7.7, 1.5, $accent);
        }
        foreach ($cols as $i => [$lab, , $align]) {
            [$dx, $dw] = $i === 0 ? [1, 0] : ($i === $di ? [2, 0] : [0, 2]);
            $label($xs[$i] + $dx, $y, $lab, $widths[$i] - $dw, $dw ? $align : 'L', $bold ? $WHITE : $MUTED);
        }
        if (!$bold) {
            $pdf->rule($L, $y + 5.5, $R, $y + 5.5, $INK, 0.4);
        }
        return $y + 5.5;
    };
    $y = $tableHead($y);
    $dw = $widths[$di] - 4;
    foreach ($spec['rows'] as $row) {
        $dh = $height($dw, $row['description'], 9.5, true, 1.3);
        $th = $height($dw, $row['details'], 8.5, false, 1.35);
        $rowH = $dh + $th + 6.5;
        if ($y + $rowH > $BOTTOM) {
            $y = $tableHead($newPage());
        }
        $ty = $y + 3.3;
        foreach ($cols as $i => [, , $align, $key]) {
            if ($i === $di) {
                $multi($xs[$i] + 2, $ty, $dw, $row['description'], 9.5, true, $INK, 1.3);
                $multi($xs[$i] + 2, $ty + $dh + 0.3, $dw, $row['details'], 8.5, false, $MUTED, 1.35);
            } elseif ($i === 0) {
                $cell($xs[$i] + 1, $ty, $widths[$i], $row[$key] ?? '', 9, false, $FAINT);
            } else {
                $cell($xs[$i], $ty, $widths[$i] - 2, $row[$key] ?? '', 9.5, false, $TXT, $align);
            }
        }
        $y += $rowH;
        $pdf->rule($L, $y, $R, $y, $LINE, 0.2);
    }

    // ---- totals
    if ($spec['totals']) {
        if ($y + 5 + 6.5 * count($spec['totals']) + 12 > $BOTTOM) {
            $y = $newPage();
        }
        [$tx, $tw] = [$R - 84, 84.0];
        $y += 5;
        foreach ($spec['totals'] as [$lab, $val, $kind]) {
            if ($kind === 'n') {
                $cell($tx + 3, $y, 44, $lab, 9.5);
                $cell($tx, $y, $tw - 3, $val, 9.5, true, $INK, 'R');
                $y += 6.5;
            } elseif ($kind === 't') {
                $pdf->rule($tx, $y + 0.5, $R, $y + 0.5, $INK, 0.4);
                $cell($tx + 3, $y + 2.5, 40, $lab, 12, true, $INK);
                $cell($tx, $y + 2.5, $tw - 3, $val, 12, true, $INK, 'R');
                $y += 10;
            } else {
                $y += 1;
                $bc = $style === 'minimal' ? $accent : $WHITE;
                $style === 'minimal' ? $pdf->rule($tx, $y, $R, $y, $accent, 0.6) : $pdf->box($tx, $y, $tw, 9.5, 2.2, $accent);
                $cell($tx + 3, $y + 2.4, 44, $lab, 10.5, true, $bc);
                $cell($tx, $y + 2.4, $tw - 3, $val, 10.5, true, $bc, 'R');
                $y += 9.5;
            }
        }
    }

    // ---- payment details / notes / terms (two columns)
    $colw = ($W - 10) / 2;
    $y += 10;
    foreach (array_chunk($spec['blocks'], 2) as $pair) {
        $h = max(array_map(fn($b) => 5 + $height($colw, $b[1], 8.5, false, 1.45), $pair));
        if ($y + $h > $BOTTOM) {
            $y = $newPage();
        }
        foreach ($pair as $i => [$t, $v]) {
            $x = $L + $i * ($colw + 10);
            $label($x, $y, $t, $colw);
            $multi($x, $y + 5, $colw, $v, 8.5, false, $SLATE, 1.45);
        }
        $y += $h + 6;
    }

    // ---- signature boxes (delivery orders)
    if ($spec['signatures']) {
        if ($y + 36 > $BOTTOM) {
            $y = $newPage();
        }
        $y += 6;
        $n = count($spec['signatures']);
        $sw = ($W - 10 * ($n - 1)) / $n;
        foreach ($spec['signatures'] as $i => $lab) {
            $x = $L + $i * ($sw + 10);
            $label($x, $y, $lab, $sw);
            $pdf->rule($x, $y + 20, $x + $sw, $y + 20, $INK, 0.3);
            $cell($x, $y + 21.5, $sw, $sigLines[0], 7.5, false, $MUTED);
            $cell($x, $y + 25.5, $sw, $sigLines[1], 7.5, false, $MUTED);
        }
    }
    $pdf->footers($footer, $FAINT);
    return $pdf->Output('S');
}

/** The logo as a file for the PDF: [path, width mm, height mm, type], or null. A broken logo must never stop the PDF. */
function logo_file(string $data): ?array
{
    if (!preg_match('#^data:image/(png|jpe?g);base64,#', $data, $m)) {
        return null;
    }
    $raw = base64_decode(substr($data, strlen($m[0])));
    $size = @getimagesizefromstring((string)$raw);
    if (!$size || !$size[0] || !$size[1] || !in_array($size[2], [IMAGETYPE_PNG, IMAGETYPE_JPEG], true)) {
        return null;
    }
    $f = tempnam(store_dir(), 'img');
    file_put_contents($f, $raw);
    $type = $size[2] === IMAGETYPE_PNG ? 'png' : 'jpg';
    try {  // try it first: some PNG kinds (interlaced, 16-bit) cannot be placed directly
        $t = new tFPDF();
        $t->AddPage();
        $t->Image($f, 0, 0, 10, 0, $type);
    } catch (Throwable) {
        $im = function_exists('imagecreatefromstring') ? @imagecreatefromstring($raw) : false;
        if (!$im) {
            @unlink($f);
            return null;
        }
        imageinterlace($im, false);
        imagesavealpha($im, true);
        imagepng($im, $f);
        $type = 'png';
    }
    $h = min(15.0, 48.0 * $size[1] / $size[0]);
    return [$f, $h * $size[0] / $size[1], $h, $type];
}
