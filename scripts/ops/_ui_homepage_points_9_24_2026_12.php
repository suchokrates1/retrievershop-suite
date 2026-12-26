<?php
/**
 * Punkty 9-24 przegladu strony glownej: kolejnosc sekcji, menu z kategoriami,
 * wyszukiwarka, stopka, krój pisma, opisy zdjec i lzejsze obrazy.
 * Najpierw skopiuj labrador-hero.webp, lapki-tlo.webp i lapki-tlo-telefon.webp do uploads/2026/12.
 *
 * Uzycie: php _ui_homepage_points_9_24_2026_12.php        (proba, nic nie zapisuje)
 *         php _ui_homepage_points_9_24_2026_12.php zapisz
 */
if (PHP_SAPI !== 'cli') {
    exit;
}
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/image.php';

const RS_HOME = 595;
const RS_DOG_OLD = 2149;
$write = ($argv[1] ?? '') === 'zapisz';
$fail = static function (string $m): void {
    fwrite(STDERR, $m . ", przerywam\n");
    exit(1);
};
$dir = wp_upload_dir()['basedir'] . '/2026/12/';
$base = wp_upload_dir()['baseurl'] . '/2026/12/';
foreach (['labrador-hero.webp', 'lapki-tlo.webp', 'lapki-tlo-telefon.webp'] as $f) {
    is_file($dir . $f) || $fail("Brak pliku $f");
}

// --- Elementor
$data = json_decode((string) get_post_meta(RS_HOME, '_elementor_data', true), true);
$order = ['09dd176', 'a7c3e10', 'de4aaf6', '3a2c791', '7626a2c', '5bfced7', 'rstrust1', 'd796670', 'rsfaqhd1', 'rsfaq001', '8bbb2f0', 'b0a9791', 'f950bb0', 'rsblog1'];
is_array($data) || $fail('Brak danych Elementora');
$by = array_column($data, null, 'id');
$now = array_keys($by);
$want = $order;
sort($now);
sort($want);
$now === $want || $fail('Sekcje roznia sie od oczekiwanych');

// --- Menu i kategorie
$menu = 51;
$cats = [
    'szelki' => 'Szelki', 'smycze' => 'Smycze', 'obroza' => 'Obroże', 'pasy-bezpieczenstwa' => 'Pasy bezpieczeństwa',
    'saszetki' => 'Saszetki', 'pas-trekkingowy' => 'Pasy trekkingowe', 'kapok' => 'Kapoki', 'kamizelka' => 'Kamizelki',
    'amortyzator' => 'Amortyzatory', 'linka' => 'Linki',
];
$parent = 0;
foreach (wp_get_nav_menu_items($menu) ?: [] as $it) {
    if ($it->title === 'Produkty') {
        $parent = (int) $it->ID;
    }
    if ((int) $it->menu_item_parent > 0) {
        $fail('Menu ma juz podpozycje');
    }
}
$parent || $fail('Brak pozycji Produkty');
$terms = [];
foreach ($cats as $slug => $label) {
    $terms[$slug] = get_term_by('slug', $slug, 'product_cat') ?: $fail("Brak kategorii $slug");
}

// --- Naglowek, krój pisma
$mods = get_option('theme_mods_blocksy-child');
$sec = &$mods['header_placements']['sections'][0];
$sec['id'] === 'type-1' || $fail('Inny naglowek');
$n = 0;
foreach (['desktop', 'mobile'] as $dev) {
    foreach ($sec[$dev] as &$row) {
        if ($row['id'] !== 'middle-row') {
            continue;
        }
        foreach ($row['placements'] as &$pl) {
            if ($pl['id'] === 'end' && !in_array('search', $pl['items'], true)) {
                array_unshift($pl['items'], 'search');
                $n++;
            }
        }
        unset($pl);
    }
    unset($row);
}
$n === 2 || $fail('Nie dodano wyszukiwarki');
$white = ['default' => ['color' => 'rgba(255, 255, 255, 0.5)'], 'hover' => ['color' => 'var(--theme-palette-color-8)']];
$sec['items'][] = ['id' => 'search', 'values' => [
    'searchHeaderIconSize' => '26', 'search_label' => 'Szukaj',
    'searchHeaderIconColor' => $white, 'transparentSearchHeaderIconColor' => $white,
    'stickySearchHeaderIconColor' => ['default' => ['color' => 'var(--theme-palette-color-4)'], 'hover' => ['color' => 'var(--theme-palette-color-2)']],
]];
unset($sec);
$fonts = 0;
for ($h = 1; $h <= 6; $h++) {
    if (($mods["h{$h}Typography"]['family'] ?? '') === 'IBM Plex Serif') {
        $mods["h{$h}Typography"]['family'] = 'Poppins';
        $fonts++;
    }
}
$mods['buttonRadius'] = ['top' => '25px', 'bottom' => '25px', 'left' => '25px', 'right' => '25px', 'linked' => true];

// --- Stopka
$w = get_option('widget_block');
$one = static function (string $s, string $a, string $b) use ($fail): string {
    substr_count($s, $a) === 1 || $fail("Stopka: brak wzorca $a");
    return str_replace($a, $b, $s);
};
$w[23]['content'] = $one($one($one($w[23]['content'], '{"level":4,', '{"level":3,'), '<h4', '<h3'), '</h4>', '</h3>');
$w[24]['content'] = $one($one($one($w[24]['content'], '{"level":4}', '{"level":3}'), '<h4', '<h3'), '</h4>', '</h3>');
$links = [
    '/dostawa/' => 'Dostawa i płatności', '/zwroty/' => 'Zwroty (14 dni)', '/faq/' => 'Pytania i odpowiedzi',
    '/refund_returns/' => 'Regulamin sklepu', '/polityka-prywatnosci/' => 'Polityka prywatności',
];
$li = '';
foreach ($links as $u => $t) {
    $li .= '<li><a href="' . $u . '">' . $t . '</a></li>';
}
$w[25]['content'] = "<!-- wp:html -->\n<h3>Informacje</h3><ul class=\"rs-footer-links\">$li</ul>\n<!-- /wp:html -->";

// --- Zdjecie produktu
$soft = wc_get_product(5194);
($soft && (int) $soft->get_image_id() === 4242 && get_attached_file(7127)) || $fail('Zdjecie Adventure Soft juz inne');

echo "sekcje, menu ($parent), naglowek, kroje ($fonts), stopka i zdjecie: gotowe do zapisu\n";
if (!$write) {
    echo "proba, nic nie zapisano\n";
    exit(0);
}
kses_remove_filters();

$file = $dir . 'labrador-hero.webp';
$dog = attachment_url_to_postid($base . 'labrador-hero.webp');
if (!$dog) {
    $dog = wp_insert_attachment(['post_mime_type' => 'image/webp', 'post_title' => 'Czarny labrador w pomarańczowych szelkach', 'post_status' => 'inherit'], $file);
    wp_update_attachment_metadata($dog, wp_generate_attachment_metadata($dog, $file));
}
$alt = 'Czarny labrador w pomarańczowych szelkach';
update_post_meta($dog, '_wp_attachment_image_alt', $alt);
update_post_meta(RS_DOG_OLD, '_wp_attachment_image_alt', $alt);
update_post_meta(2796, '_wp_attachment_image_alt', 'Retriever Shop');

$box = static fn($t, $r, $b, $l) => ['unit' => 'px', 'top' => (string) $t, 'right' => (string) $r, 'bottom' => (string) $b, 'left' => (string) $l, 'isLinked' => false];
$set = [
    'rstrust1' => ['padding' => $box(62, 0, 16, 0), 'padding_tablet' => $box(46, 0, 14, 0), 'padding_mobile' => $box(38, 0, 12, 0)],
    'd796670' => ['background_color' => '#EEF2F1', 'padding' => $box(16, 0, 62, 0), 'padding_tablet' => $box(14, 0, 46, 0), 'padding_mobile' => $box(12, 0, 38, 0)],
    'rsfaqhd1' => ['background_color' => '#FFFCFA'], 'rsfaq001' => ['background_color' => '#FFFCFA'],
    '9f5774c' => ['header_size' => 'h2'],
    '09dd176' => [
        'background_overlay_image' => ['url' => $base . 'lapki-tlo.webp', 'id' => '', 'size' => '', 'alt' => '', 'source' => 'url'],
        'background_overlay_image_mobile' => ['url' => $base . 'lapki-tlo-telefon.webp', 'id' => '', 'size' => '', 'alt' => '', 'source' => 'url'],
    ],
];
$walk = static function (array &$els) use (&$walk, $set, $dog, $base, $alt): void {
    foreach ($els as $i => &$el) {
        if ($el['id'] === '967b250') {
            unset($els[$i]);
            continue;
        }
        if (isset($set[$el['id']])) {
            $el['settings'] = array_merge((array) $el['settings'], $set[$el['id']]);
        }
        if ((int) ($el['settings']['image']['id'] ?? 0) === RS_DOG_OLD) {
            $el['settings']['image'] = ['url' => $base . 'labrador-hero.webp', 'id' => $dog, 'alt' => $alt, 'source' => 'library', 'size' => ''];
        }
        if (!empty($el['elements'])) {
            $walk($el['elements']);
        }
    }
    unset($el);
    $els = array_values($els);
};
$data = array_map(static fn($id) => $by[$id], $order);
$walk($data);
update_post_meta(RS_HOME, '_elementor_data', wp_slash(wp_json_encode($data)));
delete_post_meta(RS_HOME, '_elementor_element_cache');

$pos = 100;
foreach ($cats as $slug => $label) {
    $r = wp_update_nav_menu_item($menu, 0, [
        'menu-item-title' => $label, 'menu-item-object' => 'product_cat', 'menu-item-object-id' => $terms[$slug]->term_id,
        'menu-item-type' => 'taxonomy', 'menu-item-parent-id' => $parent, 'menu-item-position' => $pos++, 'menu-item-status' => 'publish',
    ]);
    if (is_wp_error($r)) {
        $fail($r->get_error_message());
    }
}
update_option('theme_mods_blocksy-child', $mods);
update_option('widget_block', $w);
$soft->set_image_id(7127);
$soft->save();
do_action('blocksy:dynamic-css:refresh-caches');
rs_elementor_regenerate_home_css();
echo "zapisano, zdjecie psa: $dog\n";
