<?php
/**
 * Ramka z rabatem jako karta na granicy hero i jasnej sekcji: trafia do kontenera
 * paska z warunkami (a7c3e10) z ujemnym marginesem, wiec nie zalezy od swojej wysokosci.
 * Uruchamiac po _ui_homepage_hero_2026_12.php.
 *
 * Uzycie: php _ui_homepage_promo_card_2026_12.php        (proba, nic nie zapisuje)
 *         php _ui_homepage_promo_card_2026_12.php zapisz
 */
if (PHP_SAPI !== 'cli') {
    exit;
}
require '/var/www/html/wp-load.php';

const RS_HOME = 595;
$box = static fn($t, $r, $b, $l) => [
    'unit' => 'px', 'top' => (string) $t, 'right' => (string) $r, 'bottom' => (string) $b, 'left' => (string) $l, 'isLinked' => false,
];
$data = json_decode((string) get_post_meta(RS_HOME, '_elementor_data', true), true);
if (!is_array($data) || array_column(array_slice($data, 0, 3), 'id') !== ['09dd176', 'a7c3e10', 'ae456a8']) {
    fwrite(STDERR, "Strona rozni sie od oczekiwanej, przerywam\n");
    exit(1);
}
$data[0]['settings'] = array_merge($data[0]['settings'], [
    'padding' => $box(190, 0, 167, 0), 'padding_tablet' => $box(180, 0, 166, 0), 'padding_mobile' => $box(128, 0, 150, 0),
]);
$promo = $data[2];
$promo['isInner'] = true;
$promo['settings'] = array_merge($promo['settings'], [
    'width' => ['unit' => 'px', 'size' => 900, 'sizes' => []],
    'margin' => $box(-95, 0, 0, 0), 'margin_tablet' => $box(-110, 0, 0, 0), 'margin_mobile' => $box(-110, 0, 0, 0),
    'z_index' => 2,
]);
array_unshift($data[1]['elements'], $promo);
$gap = static fn($n) => ['unit' => 'px', 'size' => $n, 'column' => (string) $n, 'row' => (string) $n, 'isLinked' => true];
$data[1]['settings'] = array_merge($data[1]['settings'], [
    'flex_direction' => 'column', 'flex_align_items' => 'stretch',
    'flex_gap' => $gap(36), 'flex_gap_mobile' => $gap(28),
]);
array_splice($data, 2, 1);
echo implode(' ', array_column($data, 'id')), "\n";
if (($argv[1] ?? '') !== 'zapisz') {
    echo "proba, nic nie zapisano\n";
    exit(0);
}
update_post_meta(RS_HOME, '_elementor_data', wp_slash(wp_json_encode($data)));
delete_post_meta(RS_HOME, '_elementor_element_cache');
rs_elementor_regenerate_home_css();
echo "zapisano\n";
