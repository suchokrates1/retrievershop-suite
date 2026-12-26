<?php
/**
 * Zdjecia we wpisach: odtworzone brakujace pliki, ilustracje w wpisach bez zdjec,
 * zdjecia glowne z psami. Pliki musza juz lezec w uploads/2026/12
 * (folder rs-blog-sq nalezy do roota, wiec brakujace pliki dostaja tu nowy adres).
 *
 * Uzycie: php _ui_blog_photos_2026_12.php        (proba, nic nie zapisuje)
 *         php _ui_blog_photos_2026_12.php zapisz
 */
if (PHP_SAPI !== 'cli') {
    exit;
}
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/image.php';
$write = ($argv[1] ?? '') === 'zapisz';
$up = wp_upload_dir();
$fail = static function (string $m): void {
    fwrite(STDERR, "$m, przerywam\n");
    exit(1);
};

$feat = [ // wpis => [plik, opis]
    6069 => ['rs-glowne-prezentownik-5595.jpg', 'Pies w turkusowej obroży na tle jesiennych drzew'],
    6065 => ['rs-glowne-amortyzator-3653.jpg', 'Bulterier w czerwonych szelkach na czerwonej smyczy'],
    6063 => ['rs-glowne-trekking-4327.jpg', 'Husky w pomarańczowych szelkach na leśnej drodze'],
    6061 => ['rs-glowne-bieganie-3384.jpg', 'Czarny pies i opiekunka z limonkowym pasem trekkingowym na łące'],
    5820 => ['rs-glowne-rozmiar-5903.jpg', 'Pies w czerwonych szelkach na piasku'],
    5824 => ['rs-glowne-szelki-obroza-5901.jpg', 'Beagle w czarnych szelkach w lesie'],
];
$body = [ // wpis => [poczatek naglowka h2, nr zdjecia, opis, podpis]
    6069 => [
        ['1. Front Line Premium', 3597, 'Wyżeł weimarski w granatowych szelkach', 'Szelki Front Line Premium na spacerze'],
        ['3. Kamizelka', 3906, 'Dalmatyńczyk w liliowej kamizelce chłodzącej', 'Kamizelka chłodząca Truelove'],
        ['4. Pas samochodowy', 3987, 'Pas samochodowy dla psa Truelove Premium', 'Pas samochodowy Truelove Premium'],
    ],
    6063 => [],
    5828 => [
        ['Wybierz stałe miejsce', 5916, 'Pies w foteliku na siedzeniu samochodu', 'Stałe miejsce psa w samochodzie'],
        ['Pas i szelki', 3987, 'Pas samochodowy dla psa Truelove Premium', 'Pas samochodowy Truelove Premium'],
    ],
    5821 => [
        ['Jak połączyć pas', 3987, 'Pas samochodowy z karabińczykiem do szelek', 'Karabińczyk pasa wpina się w szelki'],
        ['Wsiadanie i wysiadanie', 5917, 'Duży pies wygląda przez okno samochodu', 'Smycz przypnij, zanim otworzysz drzwi'],
    ],
    5826 => [
        ['Handy', 4173, 'Czerwona smycz dla psa Truelove Handy', 'Smycz Truelove Handy'],
        ['Active Pro+', 4309, 'Smycz dla psa Truelove Active Pro+ z dwoma karabińczykami', 'Smycz Truelove Active Pro+'],
        ['Adventure', 3756, 'Smycze Truelove Adventure w różnych kolorach', 'Kolory smyczy Truelove Adventure'],
        ['Do szelek czy obroży', 3692, 'Owczarek na smyczy przypiętej do szelek', 'Smycz przypięta do szelek'],
    ],
    5825 => [
        ['Front Line Premium Cordura', 3881, 'Dwa psy w szelkach na łące o zachodzie słońca', 'Szelki Front Line Premium Cordura'],
        ['Przymiarka', 3775, 'Wyżeł weimarski w fioletowych szelkach', 'Dopasowane szelki na dużym psie'],
        ['Szelki i smycz', 3689, 'Owczarek w czarnych szelkach na smyczy', 'Szelki Safe Hiking i smycz'],
    ],
    5824 => [
        ['Kiedy szelki', 3859, 'Pies w czarnych szelkach siedzi na trawie', 'Szelki rozkładają nacisk na klatkę piersiową'],
        ['Kiedy obroża', 5989, 'Beagle w różowej obroży', 'Obroża Truelove Active'],
    ],
    5827 => [
        ['Gdzie mierzyć', 5990, 'Pies w limonkowej obroży', 'Obroża na szyi psa'],
        ['Obroża z adresówką', 5991, 'Pies w niebieskiej obroży z adresówką', 'Obroża z adresówką'],
    ],
    5820 => [
        ['Pomiar klatki piersiowej', 3768, 'Schemat pomiaru psa: A obwód szyi, B obwód klatki piersiowej', 'A: obwód szyi, B: obwód klatki piersiowej'],
        ['Próba po założeniu', 3698, 'Biały pies w czarnych szelkach na drewnianym tarasie', 'Szelki po dopasowaniu'],
    ],
];

$file = static function (string $n) use ($up, $fail): string {
    $f = $up['basedir'] . '/2026/12/' . $n;
    is_file($f) || $fail("Brak pliku $n");
    return $f;
};
$new = [];
foreach ($body as $id => $rows) {
    $html = (string) get_post_field('post_content', $id);
    foreach ($rows as [$head, $n, $alt, $cap]) {
        $name = "rs-tresc-$n.jpg";
        [$w, $h] = getimagesize($file($name));
        str_contains($html, $name) && $fail("Wpis $id ma juz $name");
        $fig = "\n" . '<figure class="wp-block-image size-large rs-blog-img"><img src="' . esc_url($up['baseurl'] . '/2026/12/' . $name)
            . '" alt="' . esc_attr($alt) . '" width="' . $w . '" height="' . $h . '" loading="lazy" /><figcaption>' . esc_html($cap) . '</figcaption></figure>' . "\n";
        $html = preg_replace_callback('/<h2[^>]*>\s*' . preg_quote($head, '/') . '.*?<\/h2>/us', static fn($m) => $m[0] . $fig, $html, 1, $c);
        $c === 1 || $fail("Wpis $id: brak naglowka $head");
    }
    if ($rows) {
        $new[$id] = $html;
    }
}
$missing = 0;
foreach (get_posts(['numberposts' => -1]) as $p) {
    $html = $new[$p->ID] ?? $p->post_content;
    preg_match_all('~/uploads/rs-blog-sq/([^"]+)~', $html, $m);
    foreach (array_unique($m[1]) as $r) {
        if (!is_file($up['basedir'] . '/rs-blog-sq/' . $r)) {
            $file($r);
            $html = str_replace("/uploads/rs-blog-sq/$r", "/uploads/2026/12/$r", $html);
            $new[$p->ID] = $html;
            $missing++;
        }
    }
}
foreach ($feat as [$n]) {
    $file($n);
}
echo 'wpisy do uzupelnienia: ' . count($new) . ', zdjecia glowne: ' . count($feat) . ", nowe adresy brakujacych plikow: $missing\n";
if (!$write) {
    echo "proba, nic nie zapisano\n";
    exit(0);
}
kses_remove_filters();
$attach = static function (string $n, string $alt) use ($up, $file): int {
    $url = $up['baseurl'] . '/2026/12/' . $n;
    $id = attachment_url_to_postid($url);
    if (!$id) {
        $id = wp_insert_attachment(['post_mime_type' => 'image/jpeg', 'post_title' => $alt, 'post_status' => 'inherit', 'guid' => $url], $file($n));
        wp_update_attachment_metadata($id, wp_generate_attachment_metadata($id, $file($n)));
        update_post_meta($id, '_wp_attachment_image_alt', $alt);
    }
    return $id;
};
foreach ($feat as $id => [$n, $alt]) {
    set_post_thumbnail($id, $attach($n, $alt));
}
foreach ($new as $id => $html) {
    wp_update_post(['ID' => $id, 'post_content' => wp_slash($html)]);
}
// Zdjecia z tresci tez wpisujemy do biblioteki, zeby sprzatanie nieuzywanych plikow ich nie skasowalo.
foreach ($body as $rows) {
    foreach ($rows as [, $n, $alt]) {
        $attach("rs-tresc-$n.jpg", $alt);
    }
}
foreach (get_posts(['numberposts' => -1]) as $p) {
    preg_match_all('~<img[^>]+/uploads/2026/12/(rs-sq-[^"]+)"[^>]*alt="([^"]*)"~', $p->post_content, $m, PREG_SET_ORDER);
    foreach ($m as [, $n, $alt]) {
        $attach($n, html_entity_decode($alt));
    }
}
$mods = get_option('theme_mods_blocksy-child');
$mods['singleProductPriceFont']['family'] = 'Poppins';
update_option('theme_mods_blocksy-child', $mods);
echo "zapisano\n";
