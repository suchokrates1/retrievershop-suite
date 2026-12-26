<?php
/**
 * Poprawki strony glownej z przegladu 26.12.2026: linki kategorii i przyciskow,
 * kontrast, ramka rabatu na telefonie, jednakowe odstepy sekcji, ciemniejszy koral.
 *
 * Uzycie: php _ui_homepage_fixes_2026_12.php        (proba, nic nie zapisuje)
 *         php _ui_homepage_fixes_2026_12.php zapisz
 */
if (PHP_SAPI !== 'cli') {
    exit;
}
require '/var/www/html/wp-load.php';

const RS_HOME = 595;
const RS_RETURNS = 16;
const RS_OLD = '#C45C3E';
const RS_NEW = '#B04C30';
$write = ($argv[1] ?? '') === 'zapisz';

$box = static fn($t, $r, $b, $l, $u = 'px') => [
    'unit' => $u, 'top' => (string) $t, 'right' => (string) $r, 'bottom' => (string) $b, 'left' => (string) $l, 'isLinked' => false,
];
// [gora, dol] dla komputera, tabletu i telefonu + odstep boczny.
$pad = static fn(array $d, array $t, array $m, array $sd, ?array $st = null, ?array $sm = null) => [
    'padding' => $box($d[0], $sd[0], $d[1], $sd[1]),
    'padding_tablet' => $box($t[0], ($st ?? $sd)[0], $t[1], ($st ?? $sd)[1]),
    'padding_mobile' => $box($m[0], ($sm ?? $sd)[0], $m[1], ($sm ?? $sd)[1]),
    'margin' => $box(0, 0, 0, 0),
    'margin_tablet' => $box(0, 0, 0, 0),
    'margin_mobile' => $box(0, 0, 0, 0),
];
$head = $pad([72, 0], [56, 0], [48, 0], [10, 10]);
$body = $pad([32, 72], [28, 56], [24, 48], [10, 10]);
// Stare sekcje maja 10 px wlasnego odstepu w kolumnie, stad 62 / 46 / 38.
$legacy = $pad([62, 62], [46, 46], [38, 38], [0, 0]);

$cta = ['text' => 'Zobacz wszystkie produkty'];
$light = ['button_text_color' => '#FFFCFA', '__globals__' => ['button_text_color' => '']];

$changes = [
    'f1ac15a' => $cta, 'a58166d' => $cta + $light, 'b5147df' => $cta + $light,
    'fea9231' => ['text' => 'Odbierz rabat 10%', 'background_color' => RS_NEW],
    '9f5774c' => [
        'typography_line_height' => ['unit' => 'em', 'size' => 1.2, 'sizes' => []],
        'typography_line_height_tablet' => ['unit' => 'em', 'size' => 1.2, 'sizes' => []],
        'typography_line_height_mobile' => ['unit' => 'em', 'size' => 1.2, 'sizes' => []],
    ],
    'ae456a8' => [
        'padding' => $box(48, 40, 48, 40),
        'margin' => $box(-2, 25, 5, 25, '%'),
        'width_tablet' => ['unit' => '%', 'size' => 84, 'sizes' => []],
        'margin_tablet' => $box(-2, 8, 7, 8, '%'),
        'width_mobile' => ['unit' => '%', 'size' => 90, 'sizes' => []],
        'margin_mobile' => $box(-30, 5, 13, 5, '%'),
    ],
    '01febe0' => ['padding' => $box(0, 0, 0, 20), 'padding_tablet' => $box(0, 0, 0, 16), 'width' => ['unit' => '%', 'size' => 50], 'width_tablet' => ['unit' => '%', 'size' => 48]],
    '0375e3d' => ['width' => ['unit' => '%', 'size' => 37], 'width_tablet' => ['unit' => '%', 'size' => 38], 'width_mobile' => ['unit' => '%', 'size' => 100]],
    'de4aaf6' => $head, '7626a2c' => $head, '8bbb2f0' => $head,
    'rsfaqhd1' => $pad([72, 0], [56, 0], [48, 0], [20, 20]),
    '3a2c791' => $body, '5bfced7' => $body, 'b0a9791' => $body,
    'rstrust1' => $legacy, 'd796670' => $legacy,
    'rsfaq001' => $pad([22, 62], [18, 46], [14, 38], [0, 0]),
    'rsblog1' => $pad([72, 72], [56, 56], [48, 48], [20, 20]),
    'f950bb0' => $pad([72, 72], [56, 56], [48, 48], [50, 80], [80, 80], [30, 30]),
];
$links = ['f1ac15a' => '/produkty/', 'a58166d' => '/produkty/', 'b5147df' => '/produkty/'];
$remove = ['57ba1c7', 'f61d783'];

$data = json_decode((string) get_post_meta(RS_HOME, '_elementor_data', true), true);
if (!is_array($data)) {
    fwrite(STDERR, "Brak danych Elementora\n");
    exit(1);
}
$done = [];
$tiles = 0;
$walk = static function (array &$els) use (&$walk, $changes, $links, $remove, &$done, &$tiles): void {
    foreach ($els as $i => &$el) {
        $id = $el['id'];
        if (in_array($id, $remove, true)) {
            $done[$id] = true;
            unset($els[$i]);
            continue;
        }
        $s = &$el['settings'];
        if (isset($changes[$id])) {
            $c = $changes[$id];
            if (isset($c['__globals__'])) {
                $c['__globals__'] += (array) ($s['__globals__'] ?? []);
            }
            $s = array_merge((array) $s, $c);
            $done[$id] = true;
        }
        if (isset($links[$id])) {
            $s['link']['url'] = $links[$id];
        }
        if (is_array($s) && preg_match('~^/produkty/\?kategorie=([a-z-]+)$~', (string) ($s['link']['url'] ?? ''), $m)) {
            if (!get_term_by('slug', $m[1], 'product_cat')) {
                fwrite(STDERR, "Brak kategorii {$m[1]}\n");
                exit(1);
            }
            $s['link']['url'] = "/kategoria-produktu/{$m[1]}/";
            $tiles++;
            echo "kafel {$m[1]}\n";
        }
        unset($s);
        if (!empty($el['elements'])) {
            $walk($el['elements']);
        }
    }
    unset($el);
    $els = array_values($els);
};
$walk($data);
$missing = array_diff(array_merge(array_keys($changes), $remove), array_keys($done));
echo 'kafle: ', $tiles, ', elementy: ', count($done), ', brakujace: ', implode(',', $missing) ?: 'brak', "\n";
if ($missing || $tiles !== 10) {
    fwrite(STDERR, "Strona rozni sie od oczekiwanej, przerywam\n");
    exit(1);
}

$css = wp_get_custom_css();
$css_new = str_ireplace(RS_OLD, RS_NEW, $css, $n_css);
$mods = get_option('theme_mods_blocksy-child');
$n_mods = 0;
array_walk_recursive($mods, static function (&$v) use (&$n_mods) {
    if (is_string($v) && strcasecmp($v, RS_OLD) === 0) {
        $v = RS_NEW;
        $n_mods++;
    }
});
$filters = get_option('wpc_filter_settings');
$n_filters = 0;
if (is_array($filters) && strcasecmp((string) ($filters['primary_color'] ?? ''), RS_OLD) === 0) {
    $filters['primary_color'] = RS_NEW;
    $n_filters = 1;
}
$returns = str_ireplace(RS_OLD, RS_NEW, (string) get_post(RS_RETURNS)->post_content, $n_returns);
echo "koral: css {$n_css}, motyw {$n_mods}, filtry {$n_filters}, zwroty {$n_returns}\n";
if (!$write) {
    echo "proba, nic nie zapisano\n";
    exit(0);
}

// W CLI nie ma uzytkownika, wiec WordPress filtrowalby CSS i style jak obcy HTML.
kses_remove_filters();
update_post_meta(RS_HOME, '_elementor_data', wp_slash(wp_json_encode($data)));
delete_post_meta(RS_HOME, '_elementor_element_cache');
update_option('theme_mods_blocksy-child', $mods);
$r = wp_update_custom_css_post($css_new);
if (is_wp_error($r)) {
    fwrite(STDERR, $r->get_error_message() . "\n");
    exit(1);
}
if ($n_filters) {
    update_option('wpc_filter_settings', $filters);
}
if ($n_returns) {
    global $wpdb;
    $wpdb->update($wpdb->posts, ['post_content' => $returns], ['ID' => RS_RETURNS]);
    clean_post_cache(RS_RETURNS);
}
do_action('blocksy:dynamic-css:refresh-caches');
rs_elementor_regenerate_home_css();
echo "zapisano\n";
