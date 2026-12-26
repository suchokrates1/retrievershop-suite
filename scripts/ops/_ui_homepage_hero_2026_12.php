<?php
/**
 * Nowy pierwszy ekran strony glownej: konkretny naglowek, dwa przyciski
 * i pasek z warunkami zakupu. Style paska: retriever-ui-bg.php (.rs-usp).
 *
 * Uzycie: php _ui_homepage_hero_2026_12.php        (proba, nic nie zapisuje)
 *         php _ui_homepage_hero_2026_12.php zapisz
 */
if (PHP_SAPI !== 'cli') {
    exit;
}
require '/var/www/html/wp-load.php';

const RS_HOME = 595;
$write = ($argv[1] ?? '') === 'zapisz';
$box = static fn($t, $r, $b, $l, $u = 'px') => [
    'unit' => $u, 'top' => (string) $t, 'right' => (string) $r, 'bottom' => (string) $b, 'left' => (string) $l, 'isLinked' => false,
];
$px = static fn($n) => ['unit' => 'px', 'size' => $n, 'sizes' => []];
$inline = [
    '_element_width' => 'auto',
    '_margin' => $box(0, 12, 12, 0),
    '_margin_tablet' => $box(0, 6, 12, 6),
];
$changes = [
    '09dd176' => ['padding' => $box(190, 0, 72, 0), 'padding_tablet' => $box(180, 0, 56, 0), 'padding_mobile' => $box(128, 0, 40, 0)],
    'cb54192' => ['align_tablet' => 'center', 'padding' => $box(0, 60, 0, 0)],
    'd6d8f25' => [
        'title' => 'Szelki, obroże i smycze Truelove',
        'typography_font_size' => $px(58), 'typography_font_size_tablet' => $px(46), 'typography_font_size_mobile' => $px(34),
    ],
    '30dee96' => [
        'editor' => '<p>Na codzienny spacer i na dłuższy szlak.<br>Wysyłamy z Legnicy, dostawa InPost 0 zł.</p>',
        'typography_font_size' => $px(18), 'typography_font_size_mobile' => $px(16),
        '_margin' => $box(0, 0, 14, 0), '_margin_tablet' => $box(0, 0, 10, 0), '_margin_mobile' => $box(0, 0, 8, 0),
    ],
    'f1ac15a' => ['text' => 'Zobacz szelki'] + $inline,
    'ac4f6df' => ['margin_tablet' => $box(20, 0, 0, 0)],
    'ffaaee8' => ['width_tablet' => $px(300), 'width_mobile' => $px(180)],
    'ae456a8' => [
        'margin' => $box(5, 25, 5, 25, '%'),
        'margin_tablet' => $box(7, 8, 7, 8, '%'),
        'margin_mobile' => $box(13, 5, 13, 5, '%'),
    ],
];

$data = json_decode((string) get_post_meta(RS_HOME, '_elementor_data', true), true);
if (!is_array($data) || ($data[0]['id'] ?? '') !== '09dd176' || ($data[1]['id'] ?? '') !== 'ae456a8' || !get_term_by('slug', 'szelki', 'product_cat')) {
    fwrite(STDERR, "Strona rozni sie od oczekiwanej, przerywam\n");
    exit(1);
}
$done = [];
$walk = static function (array &$els) use (&$walk, $changes, &$done): void {
    foreach ($els as &$el) {
        if (isset($changes[$el['id']])) {
            $el['settings'] = array_merge((array) $el['settings'], $changes[$el['id']]);
            $done[] = $el['id'];
        }
        if (!empty($el['elements'])) {
            $walk($el['elements']);
        }
    }
};
$walk($data);

$col = &$data[0]['elements'][0]['elements'];
$col = array_values(array_filter($col, static fn($e) => $e['id'] !== 'b76b804'));
$button = array_search('f1ac15a', array_column($col, 'id'), true);
if (count($done) !== count($changes) || $button === false) {
    fwrite(STDERR, "Brakuje elementow, przerywam\n");
    exit(1);
}
$second = $col[$button];
$col[$button]['settings']['link']['url'] = '/kategoria-produktu/szelki/';
$second['id'] = 'a7c3e02';
$second['settings'] = array_merge($second['settings'], [
    'text' => 'Wszystkie produkty',
    '__globals__' => [],
    'background_color' => '#FFFFFF00',
    'button_text_color' => '#FFFCFA',
    'button_background_hover_color' => '#FFFCFA',
    'hover_color' => '#17383E',
    'border_border' => 'solid',
    'border_width' => $box(2, 2, 2, 2),
    'border_color' => '#FFFCFAB3',
    'text_padding' => $box(16, 28, 16, 28),
]);
array_splice($col, $button + 1, 0, [$second]);
unset($col);

array_splice($data, 1, 0, [[
    'id' => 'a7c3e10', 'elType' => 'container', 'isInner' => false,
    'settings' => [
        'content_width' => 'full', 'background_background' => 'classic', 'background_color' => '#EEF2F1',
        'padding' => $box(0, 0, 0, 0), '_title' => 'Warunki zakupu',
    ],
    'elements' => [[
        'id' => 'a7c3e11', 'elType' => 'widget', 'widgetType' => 'text-editor', 'elements' => [],
        'settings' => ['editor' => '<ul class="rs-usp"><li><strong>Oryginalne Truelove</strong> szelki, obroże, smycze i akcesoria</li>'
            . '<li><strong>Wysyłka tego samego dnia</strong> dla zamówień opłaconych do 16:00 w dni robocze</li>'
            . '<li><strong>14 dni na zwrot</strong> formularz na stronie</li></ul>'],
    ]],
]]);
echo 'elementy: ', count($done), "\n";
if (!$write) {
    echo "proba, nic nie zapisano\n";
    exit(0);
}
update_post_meta(RS_HOME, '_elementor_data', wp_slash(wp_json_encode($data)));
delete_post_meta(RS_HOME, '_elementor_element_cache');
rs_elementor_regenerate_home_css();
echo "zapisano\n";
