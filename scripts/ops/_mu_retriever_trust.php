<?php
/**
 * Plugin Name: Retriever Trust & Shop UX
 * Description: H1 hygiene, trust row, FAQ, shipping promise, related products helpers.
 */
if (!defined('ABSPATH')) {
    exit;
}

/** Demote H1 inside product description / short description to H2 (keep one real H1). */
add_filter('the_content', function ($content) {
    if (!is_singular('product') || is_admin()) {
        return $content;
    }
    $content = preg_replace('/<h1(\b[^>]*)>/i', '<h2$1>', $content);
    $content = preg_replace('/<\/h1>/i', '</h2>', $content);
    return $content;
}, 12);

add_filter('woocommerce_short_description', function ($content) {
    if (!is_string($content) || $content === '') {
        return $content;
    }
    $content = preg_replace('/<h1(\b[^>]*)>/i', '<h2$1>', $content);
    $content = preg_replace('/<\/h1>/i', '</h2>', $content);
    return $content;
}, 12);

/**
 * PDP: show unified Blocksy hero title (visual).
 * Keep Woo .product_title as the only real H1 (hero stays demoted to div);
 * hide the duplicate summary title so the hero is the visible name.
 */
add_action('wp_head', function () {
    if (!is_product()) {
        return;
    }
    echo '<style id="rs-pdp-h1">'
        . 'body.single-product .summary .product_title,'
        . 'body.single-product .entry-summary .product_title{'
        . 'position:absolute!important;width:1px!important;height:1px!important;'
        . 'padding:0!important;margin:-1px!important;overflow:hidden!important;'
        . 'clip:rect(0,0,0,0)!important;white-space:nowrap!important;border:0!important;'
        . '}'
        . '</style>';
}, 20);

/** Prefer demoting/removing Blocksy hero title on PDP when filters exist. */
add_filter('blocksy:hero:title:tag', function ($tag) {
    if (function_exists('is_product') && is_product()) {
        return 'div';
    }
    return $tag;
}, 20);

/**
 * Hard guarantee: demote Blocksy hero <h1 class="page-title"> in final HTML.
 * CSS hide is not enough for SEO crawlers.
 */
add_action('template_redirect', function () {
    if (!function_exists('is_product') || !is_product() || is_admin()) {
        return;
    }
    ob_start(function ($html) {
        if (!is_string($html) || $html === '') {
            return $html;
        }
        // Demote only the Blocksy hero page-title, keep Woo .product_title as H1.
        $html = preg_replace(
            '/<h1(\s+[^>]*\bclass="[^"]*\bpage-title\b[^"]*"[^>]*)>(.*?)<\/h1>/is',
            '<div$1>$2</div>',
            $html,
            1
        );
        return $html;
    });
}, 0);

/** FAQ shortcode for PDP / pages */
add_shortcode('rs_faq', function ($atts = []) {
    $items = [
        [
            'q' => 'Do której godziny zamówić, żeby paczka wyszła tego samego dnia?',
            'a' => 'Zamówienia opłacone <strong>do godz. 16:00</strong> w dni robocze wysyłamy tego samego dnia — <strong>kurier/paczkomat zwykle następnego dnia roboczego</strong> (InPost).',
        ],
        [
            'q' => 'Jak dobrać rozmiar szelek lub obroży?',
            'a' => 'Zmierz obwód klatki piersiowej (szelki) lub szyi (obroża) w najszerszym miejscu. Porównaj z tabelą rozmiarów na karcie produktu. Na granicy rozmiarów wybierz większy. W razie wątpliwości zadzwoń: <a href="tel:+48782865895">782 865 895</a>.',
        ],
        [
            'q' => 'Czy mogę zwrócić produkt?',
            'a' => 'Tak — masz <strong>14 dni</strong> na odstąpienie. Wniosek składasz <strong>jednym kliknięciem</strong> na stronie <a href="/wniosek-o-odstapienie/">Odstąpienie od umowy</a> (albo z Moje konto). Instrukcja odesłania: <a href="/zwroty/">Zwroty</a>.',
        ],
        [
            'q' => 'Jakie formy płatności i dostawy oferujecie?',
            'a' => 'Płatności: <strong>BLIK, szybki przelew, karta</strong>. Dostawa: <strong>InPost paczkomat i kurier — zawsze 0 zł</strong>. Wysyłka z Legnicy.',
        ],
        [
            'q' => 'Czy produkty są oryginalne Truelove?',
            'a' => 'Tak — sprzedajemy oryginalne akcesoria Truelove. Magazyn i wysyłka prowadzimy sami z Legnicy; jesteśmy dostępni telefonicznie i mailowo przy doborze rozmiaru.',
        ],
    ];
    $html = '<div class="rs-faq" itemscope itemtype="https://schema.org/FAQPage">';
    foreach ($items as $it) {
        $html .= '<details class="rs-faq__item" itemscope itemprop="mainEntity" itemtype="https://schema.org/Question">';
        $html .= '<summary itemprop="name">' . esc_html($it['q']) . '</summary>';
        $html .= '<div class="rs-faq__a" itemscope itemprop="acceptedAnswer" itemtype="https://schema.org/Answer"><div itemprop="text">' . wp_kses_post($it['a']) . '</div></div>';
        $html .= '</details>';
    }
    $html .= '</div>';
    return $html;
});

add_action('woocommerce_after_single_product_summary', function () {
    if (!is_product()) {
        return;
    }
    echo '<div class="ct-container rs-faq-wrap"><h2>Najczęstsze pytania</h2>';
    echo do_shortcode('[rs_faq]');
    echo '</div>';
}, 12);

add_action('wp_head', function () {
    if (is_admin()) {
        return;
    }
    echo '<style id="rs-trust-faq">
.rs-pdp-trust{margin:14px 0 8px}
.rs-trust-row{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 14px;margin:0;padding:12px 14px;background:var(--rs-surface-alt,#EEF2F1);border-radius:8px;font-size:13px;color:var(--rs-muted,#5A6B6B)}
.rs-trust-row strong{color:var(--rs-ink,#1A3333);display:block;font-size:13px;margin-bottom:2px}
.rs-ship-banner{margin:0 0 10px;padding:10px 14px;border-left:3px solid var(--rs-accent,#C45C3E);background:rgba(196,92,62,.08);border-radius:0 8px 8px 0;font-size:14px;color:var(--rs-ink,#1A3333);line-height:1.45}
.rs-ship-banner strong{color:var(--rs-accent,#C45C3E)}
@media (max-width:520px){.rs-trust-row{grid-template-columns:1fr}}
html[data-color-mode="dark"] .rs-trust-row,body.wp-dark-mode-active .rs-trust-row,.darkmode--activated .rs-trust-row{background:rgba(255,255,255,.06);color:#c9d1d1}
html[data-color-mode="dark"] .rs-trust-row strong,body.wp-dark-mode-active .rs-trust-row strong,.darkmode--activated .rs-trust-row strong{color:#fff}
html[data-color-mode="dark"] .rs-ship-banner,body.wp-dark-mode-active .rs-ship-banner,.darkmode--activated .rs-ship-banner{background:rgba(196,92,62,.18);color:#f0f0f0}
html[data-color-mode="dark"] .rs-ship-banner strong,body.wp-dark-mode-active .rs-ship-banner strong,.darkmode--activated .rs-ship-banner strong{color:#f0a888}
.rs-faq-wrap{margin:28px auto 12px;max-width:1100px;padding:0 20px}
.rs-faq-wrap h2{font-size:22px;margin:0 0 12px;color:var(--rs-ink,#1A3333)}
.rs-faq__item{border:1px solid rgba(26,51,51,.12);border-radius:8px;background:#fff;margin:0 0 8px;padding:0 14px}
.rs-faq__item summary{cursor:pointer;font-weight:600;padding:12px 0;color:var(--rs-ink,#1A3333);list-style:none}
.rs-faq__item summary::-webkit-details-marker{display:none}
.rs-faq__item summary{display:flex;justify-content:space-between;align-items:center;gap:16px;min-height:48px}
.rs-faq__item{overflow:hidden;transition:border-color .25s ease,box-shadow .25s ease}
.rs-faq__item[open]:not(.is-closing){border-color:rgba(176,76,48,.45);box-shadow:0 8px 22px rgba(23,56,62,.08)}
.rs-faq__item summary::after{content:"";flex:0 0 auto;width:16px;height:16px;background:linear-gradient(currentColor,currentColor) center/16px 2px no-repeat,linear-gradient(currentColor,currentColor) center/2px 16px no-repeat;color:var(--rs-accent,#B04C30);transition:transform .32s ease,background-size .32s ease}
.rs-faq__item[open]:not(.is-closing) summary::after{background-size:16px 2px,2px 0;transform:rotate(180deg)}
@media (prefers-reduced-motion:reduce){.rs-faq__item,.rs-faq__item summary::after{transition:none}}
.rs-faq__item summary:focus-visible{outline:2px solid var(--rs-accent,#B04C30);outline-offset:3px;border-radius:6px}
.rs-faq__a{padding:0 0 12px;color:var(--rs-muted,#5A6B6B);font-size:14px;line-height:1.5}
.rs-related-note{font-size:13px;color:var(--rs-muted,#5A6B6B);margin:0 0 10px}
.rs-woo-lead{margin:0 0 16px;padding:12px 14px;background:var(--rs-surface-alt,#EEF2F1);border-radius:8px;color:var(--rs-ink,#1A3333);font-size:15px;line-height:1.5}
.rs-woo-lead p{margin:0}
.rs-trust-stats{margin:8px auto 28px;max-width:1100px;padding:0 20px}
.rs-trust-stats__grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}
.rs-trust-stat{background:var(--rs-surface,#FFFCFA);border-radius:12px;padding:22px 16px;text-align:center;min-height:140px;display:flex;flex-direction:column;justify-content:center;border:1px solid rgba(26,51,51,.06)}
.rs-trust-stat__value{font-size:clamp(28px,4vw,40px);line-height:1.1;font-weight:700;color:var(--rs-accent,#C45C3E);margin:0 0 8px}
.rs-trust-stat__label{font-size:14px;line-height:1.35;color:var(--rs-ink,#1A3333);margin:0}
.rs-trust-stats__note{margin:12px 0 0;font-size:12px;color:var(--rs-muted,#5A6B6B);text-align:center}
.rs-trust-stats__note a{color:var(--rs-accent,#C45C3E)}
@media (max-width:900px){.rs-trust-stats__grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:480px){.rs-trust-stats{padding:0 6px}.rs-trust-stats__grid{gap:10px}.rs-trust-stat{min-height:110px;padding:16px 8px}}
.rs-sticky-contact{display:none}
@media (max-width:781px){
body{padding-bottom:64px}
.rs-sticky-contact{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:9999;gap:0;background:var(--rs-forest,#17383E);box-shadow:0 -4px 16px rgba(0,0,0,.15)}
.rs-sticky-contact a{flex:1;text-align:center;padding:14px 8px;color:var(--rs-on-dark,#FFFCFA);text-decoration:none;font-size:14px;font-weight:600}
.rs-sticky-contact a.rs-wa{background:#2F4F4F}
}
</style>';
}, 25);

/** Allegro ratings snapshot helpers (magazyn API + WP option cache). */
function rs_allegro_trust_data(): array {
    $cached = get_transient('rs_allegro_trust');
    if (
        is_array($cached)
        && !empty($cached['recommended_percentage'])
        && isset($cached['orders_rounded_100'])
    ) {
        return $cached;
    }
    $url = (string) get_option('rs_magazyn_trust_url', 'https://magazyn.retrievershop.pl/api/shop-trust/allegro');
    $resp = wp_remote_get($url, ['timeout' => 8, 'headers' => ['Accept' => 'application/json']]);
    $data = null;
    if (!is_wp_error($resp) && wp_remote_retrieve_response_code($resp) === 200) {
        $json = json_decode(wp_remote_retrieve_body($resp), true);
        if (is_array($json) && !empty($json['allegro']) && is_array($json['allegro'])) {
            $data = $json['allegro'];
        }
    }
    if (!$data) {
        $opt = get_option('rs_allegro_trust');
        if (is_array($opt)) {
            $data = $opt;
        }
    }
    if (!$data) {
        return [];
    }
    set_transient('rs_allegro_trust', $data, 6 * HOUR_IN_SECONDS);
    update_option('rs_allegro_trust', $data, false);
    return $data;
}

function rs_trust_stats_html(): string {
    $d = rs_allegro_trust_data();
    if (!$d) {
        return '';
    }
    $pct = (string) ($d['recommended_percentage'] ?? '');
    $ratings = (int) ($d['ratings_received_total'] ?? 0);
    $orders = (int) ($d['orders_rounded_100'] ?? 0);
    if ($orders < 100 && !empty($d['orders_total'])) {
        $orders = intdiv((int) $d['orders_total'], 100) * 100;
    }
    $since = (string) ($d['seller_since'] ?? '');
    $year = $since !== '' ? substr($since, 0, 4) : '2017';
    $url = esc_url((string) ($d['profile_url'] ?? 'https://allegro.pl/uzytkownik/Retriever_Shop'));
    if ($pct === '' || $ratings < 1) {
        return '';
    }
    $pct_show = esc_html(str_replace(',0', '', $pct));
    $cards = [
        ['value' => $pct_show . '%', 'label' => 'poleceń na Allegro'],
        ['value' => (string) $ratings, 'label' => 'ocen sprzedawcy Allegro'],
        ['value' => $orders >= 100 ? ($orders . '+') : (string) max($orders, 0), 'label' => 'zrealizowanych zamówień'],
        ['value' => 'od ' . esc_html($year), 'label' => 'prowadzimy sklep'],
    ];
    $html = '<div class="rs-trust-stats" aria-label="Statystyki zaufania">'
        . '<div class="rs-trust-stats__grid">';
    foreach ($cards as $card) {
        $html .= '<div class="rs-trust-stat">'
            . '<p class="rs-trust-stat__value">' . esc_html($card['value']) . '</p>'
            . '<p class="rs-trust-stat__label">' . esc_html($card['label']) . '</p>'
            . '</div>';
    }
    $html .= '</div>'
        . '<p class="rs-trust-stats__note">Oceny pochodzą ze sklepu Allegro '
        . '<a href="' . $url . '" target="_blank" rel="noopener">Retriever_Shop</a>.</p>'
        . '</div>';
    return $html;
}

/** Backward-compatible shortcode alias. */
function rs_allegro_badge_html(): string {
    return rs_trust_stats_html();
}

add_shortcode('rs_allegro_trust', function () {
    return rs_trust_stats_html();
});
add_shortcode('rs_trust_stats', function () {
    return rs_trust_stats_html();
});

/**
 * O nas — te same źródła co homepage (Allegro + magazyn), etykiety sekcji „cyferki”.
 */
function rs_onas_stats_html(): string {
    $d = rs_allegro_trust_data();
    if (!$d) {
        return '';
    }
    $pct = (string) ($d['recommended_percentage'] ?? '');
    $ratings = (int) ($d['ratings_received_total'] ?? 0);
    $orders_total = (int) ($d['orders_total'] ?? 0);
    $orders = (int) ($d['orders_rounded_100'] ?? 0);
    if ($orders < 100 && $orders_total > 0) {
        $orders = intdiv($orders_total, 100) * 100;
    }
    if ($orders < 1 && $orders_total > 0) {
        $orders = $orders_total;
    }
    $since = (string) ($d['seller_since'] ?? '2017-10-29');
    $start_year = (int) (substr($since, 0, 4) ?: 2017);
    $years = max(1, (int) gmdate('Y') - $start_year);
    $url = esc_url((string) ($d['profile_url'] ?? 'https://allegro.pl/uzytkownik/Retriever_Shop'));
    if ($pct === '' || $ratings < 1) {
        return '';
    }
    $pct_show = esc_html(str_replace(',0', '', $pct));
    $orders_show = $orders >= 100 ? ($orders . '+') : (string) max($orders, $orders_total);

    // 1 Lat doświadczenia · 2 Szczęśliwych zwierząt (zamówienia) · 3 Pracowników · 4 Polecenia Allegro
    $cards = [
        ['value' => $years . '+', 'label' => 'Lat doświadczenia'],
        ['value' => $orders_show, 'label' => 'Szczęśliwych zwierząt'],
        ['value' => '2', 'label' => 'Pracowników'],
        ['value' => $pct_show . '%', 'label' => 'Poleceń na Allegro'],
    ];
    $html = '<div class="rs-trust-stats rs-onas-stats" aria-label="Nasze liczby">'
        . '<div class="rs-trust-stats__grid">';
    foreach ($cards as $card) {
        $html .= '<div class="rs-trust-stat">'
            . '<p class="rs-trust-stat__value">' . esc_html($card['value']) . '</p>'
            . '<p class="rs-trust-stat__label">' . esc_html($card['label']) . '</p>'
            . '</div>';
    }
    $html .= '</div>'
        . '<p class="rs-trust-stats__note">Dane z magazynu i Allegro '
        . '<a href="' . $url . '" target="_blank" rel="noopener">Retriever_Shop</a>'
        . ' · ' . (int) $ratings . ' ocen sprzedawcy · od ' . esc_html((string) $start_year) . '.</p>'
        . '</div>';
    return $html;
}

add_shortcode('rs_onas_stats', static function () {
    return rs_onas_stats_html();
});

/**
 * Homepage trust stats: if Elementor/page content does not already include the shortcode,
 * inject the block before "Opinie klientów" (or before FAQ) in final HTML.
 */
add_action('template_redirect', function () {
    if (!is_front_page() || is_admin()) {
        return;
    }
    ob_start(function ($html) {
        if (!is_string($html) || $html === '') {
            return $html;
        }
        if (str_contains($html, 'rs-trust-stats')) {
            return $html;
        }
        $block = rs_trust_stats_html();
        if ($block === '') {
            return $html;
        }
        // Prefer just above Allegro reviews carousel / heading.
        $patterns = [
            '/(<section[^>]*class="[^"]*rs-rev[^"]*"[^>]*>)/i',
            '/(<h[2-4][^>]*>\s*Opinie klientów\s*<\/h[2-4]>)/iu',
            '/(<h[2-4][^>]*>\s*Opinie\s*<\/h[2-4]>)/iu',
        ];
        foreach ($patterns as $re) {
            $out = preg_replace($re, $block . '$1', $html, 1, $count);
            if ($count > 0 && is_string($out)) {
                return $out;
            }
        }
        return $html;
    });
}, 1);

/** Sticky phone / WhatsApp on mobile */
add_action('wp_footer', function () {
    if (is_admin()) {
        return;
    }
    echo '<div class="rs-sticky-contact" aria-label="Kontakt">'
        . '<a href="tel:+48782865895">Zadzwoń</a>'
        . '<a class="rs-wa" href="https://wa.me/48782865895" target="_blank" rel="noopener">WhatsApp</a>'
        . '</div>';
}, 40);

/** Homepage FAQ is rendered via Elementor shortcode section — do not duplicate here. */
add_filter('the_content', function ($content) {
    if (!is_front_page() || !in_the_loop() || !is_main_query() || is_admin()) {
        return $content;
    }
    // Kept as no-op: FAQ lives in Elementor ([rs_faq] section).
    return $content;
}, 30);

/** FAQ: plynne rozwijanie. Bez JS i przy ograniczonym ruchu dziala zwykle <details>. */
add_action('wp_footer', function () {
    if (is_admin()) {
        return;
    }
    echo '<script id="rs-faq-js">
document.querySelectorAll(".rs-faq__item").forEach(function(d){
  var s=d.querySelector("summary"), a=null;
  if(!s || !d.animate) return;
  s.addEventListener("click", function(e){
    if(window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    e.preventDefault();
    var opening=!d.open || d.classList.contains("is-closing");
    var from=d.offsetHeight;
    if(a) a.cancel();
    d.classList.toggle("is-closing", !opening);
    if(opening) d.open=true;
    var border=d.offsetHeight-d.clientHeight;
    var to=opening ? d.offsetHeight : s.offsetHeight+border;
    var run=a=d.animate({height:[from+"px", to+"px"]}, {duration:320, easing:"cubic-bezier(.22,1,.36,1)"});
    run.onfinish=function(){
      if(a!==run) return;
      a=null;
      if(!opening) d.open=false;
      d.classList.remove("is-closing");
    };
  });
});
</script>';
}, 30);

/* Linki informacyjne sa w stopce Blocksy (widzet block-25), bez osobnego jasnego paska. */

/** Page hero title clearance under sticky header */
add_action('wp_head', function () {
    if (is_admin() || is_front_page() || is_singular('product')) {
        return;
    }
    if (!is_page() && !is_singular('post')) {
        return;
    }
    // Cart/checkout use dedicated flush-up rules in retriever-ui-bg.php
    if (function_exists('is_cart') && is_cart()) {
        return;
    }
    if (function_exists('is_checkout') && is_checkout()) {
        return;
    }
    // Heroes unified in retriever-ui-bg.php — skip duplicate pad rules everywhere it covers.
    $woo_shop = function_exists('is_shop') && (is_shop() || (function_exists('is_product_taxonomy') && is_product_taxonomy()));
    if (
        is_page([1976, 1977, 1978, 1979, 5913, 1037, 1361])
        || $woo_shop
        || (function_exists('is_product') && is_product())
        || is_home()
        || is_front_page()
        || is_singular()
        || is_archive()
        || is_search()
    ) {
        return;
    }
    echo '<style id="rs-page-hero-pad">'
        . 'body.page .hero-section[data-type="type-2"],'
        . 'body.single-post .hero-section[data-type="type-2"]{'
        . 'padding-top:calc(var(--theme-header-absolute-height, var(--header-height, 110px)) + 40px)!important;'
        . 'padding-bottom:40px!important;'
        . 'min-height:400px!important;'
        . '}'
        . 'body.page .hero-section .page-title,'
        . 'body.single-post .hero-section .page-title{'
        . 'margin-top:0;'
        . 'font-family:Poppins,sans-serif!important;'
        . 'font-size:clamp(2.5rem,4.2vw,70px)!important;'
        . 'font-weight:700!important;'
        . 'color:var(--rs-on-dark,#FFFCFA)!important;'
        . '}'
        . '</style>';
}, 30);
