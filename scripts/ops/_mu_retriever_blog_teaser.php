<?php
/**
 * Plugin Name: Retriever Blog
 * Description: WP posts archive (/blog/ as page_for_posts) + metro grid look + homepage teaser.
 */
if (!defined('ABSPATH')) {
    exit;
}

function rs_blog_url(): string {
    $pfp = (int) get_option('page_for_posts');
    if ($pfp > 0) {
        $link = get_permalink($pfp);
        if (is_string($link) && $link !== '') {
            return $link;
        }
    }
    $page = get_page_by_path('blog');
    if ($page) {
        return get_permalink($page);
    }
    return home_url('/blog/');
}

/**
 * True on the Posts page (/blog/), not the static front page.
 */
function rs_is_posts_archive(): bool {
    return is_home() && !is_front_page();
}

function rs_blog_thumb_url(int $post_id, string $size = 'large'): string {
    $url = get_the_post_thumbnail_url($post_id, $size);
    if ($url) {
        return $url;
    }
    return 'https://retrievershop.pl/wp-content/uploads/2024/08/paw-pattern-2.svg';
}

/**
 * Build metro mosaic from an existing WP_Query (e.g. main posts archive).
 */
function rs_blog_metro_from_query(WP_Query $q): string {
    return rs_blog_metro_render_tiles(rs_blog_tiles($q));
}

function rs_blog_tiles(WP_Query $q): array {

    $tiles = [];
    while ($q->have_posts()) {
        $q->the_post();
        $id = (int) get_the_ID();
        $tiles[] = [
            'url' => get_permalink(),
            'img' => rs_blog_thumb_url($id, 'large'),
            'title' => get_the_title(),
            'date' => get_the_date('d/m/Y'),
            'date_c' => get_the_date('c'),
            'excerpt' => wp_trim_words(get_the_excerpt() ?: wp_strip_all_tags(get_the_content()), 22),
        ];
    }
    // Don't wp_reset_postdata() when using main query mid-template — reset after render.
    wp_reset_postdata();

    return $tiles;
}

/**
 * Metro mosaic inspired by Vestmedia The Plus "list-isotope-metro" style-1.
 */
function rs_blog_metro_html(int $limit = 24): string {
    $q = new WP_Query([
        'post_type' => 'post',
        'post_status' => 'publish',
        'posts_per_page' => max(1, min(40, $limit)),
        'ignore_sticky_posts' => true,
        'orderby' => 'date',
        'order' => 'DESC',
    ]);
    return rs_blog_metro_from_query($q);
}

/** Jeden kafel wpisu: strona Blog i karuzela na stronie glownej. */
function rs_blog_tile_html(array $t, string $mod): string {
    return '<a class="rs-metro__item rs-metro__item--' . esc_attr($mod) . '" href="' . esc_url($t['url']) . '">'
        . '<span class="rs-metro__bg" style="background-image:url(' . esc_url($t['img']) . ')"></span>'
        . '<span class="rs-metro__shade" aria-hidden="true"></span>'
        . '<span class="rs-metro__content">'
        . '<time class="rs-metro__date" datetime="' . esc_attr($t['date_c']) . '">' . esc_html($t['date']) . '</time>'
        . '<span class="rs-metro__title">' . esc_html($t['title']) . '</span>'
        . '<span class="rs-metro__excerpt">' . esc_html($t['excerpt']) . '</span>'
        . '</span></a>';
}

/** @param list<array{url:string,img:string,title:string,date:string,date_c:string,excerpt:string}> $tiles */
function rs_blog_metro_render_tiles(array $tiles): string {
    if (!$tiles) {
        return '';
    }

    // A → B (mirror) → C (3 equal) → A…
    $blocks = '';
    $n = count($tiles);
    $i = 0;
    $phase = 0; // 0=A, 1=B, 2=C
    while ($i < $n) {
        $left = $n - $i;
        if ($phase === 0) {
            $blocks .= '<div class="rs-metro__block rs-metro__block--a">';
            if ($left >= 1) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'large');
            }
            $blocks .= '<div class="rs-metro__stack">';
            if ($i < $n) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'small');
            }
            if ($i < $n) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'small');
            }
            $blocks .= '</div></div>';
        } elseif ($phase === 1) {
            $blocks .= '<div class="rs-metro__block rs-metro__block--b">';
            $blocks .= '<div class="rs-metro__stack">';
            if ($i < $n) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'small');
            }
            if ($i < $n) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'small');
            }
            $blocks .= '</div>';
            if ($i < $n) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'large');
            }
            $blocks .= '</div>';
        } else {
            $blocks .= '<div class="rs-metro__block rs-metro__block--c">';
            for ($k = 0; $k < 3 && $i < $n; $k++) {
                $blocks .= rs_blog_tile_html($tiles[$i++], 'third');
            }
            $blocks .= '</div>';
        }
        $phase = ($phase + 1) % 3;
    }

    return '<section class="rs-metro" aria-label="Wpisy na blogu">'
        . $blocks
        . '</section>';
}

add_shortcode('rs_blog_metro', static function ($atts = []) {
    $atts = shortcode_atts(['limit' => '24'], $atts, 'rs_blog_metro');
    return rs_blog_metro_html((int) $atts['limit']);
});

/**
 * /blog/ = real WP posts archive (Settings → Reading → Posts page).
 * Stay on Blocksy's archive canvas so type-2 hero renders; replace only the cards.
 */
add_filter('blocksy:posts-listing:canvas:custom-output', static function ($out) {
    if (!function_exists('rs_is_posts_archive') || !rs_is_posts_archive()) {
        return $out;
    }

    $html = '';
    if (function_exists('blocksy_output_hero_section')) {
        $html .= blocksy_output_hero_section(['type' => 'type-2']);
    }

    $attrs = '';
    if (function_exists('blocksy_sidebar_position_attr')) {
        $attrs .= ' ' . wp_kses_post(blocksy_sidebar_position_attr());
    }
    if (function_exists('blocksy_get_v_spacing')) {
        $attrs .= ' ' . blocksy_get_v_spacing();
    }

    $html .= '<div class="ct-container rs-blog-archive" data-rs-blog-archive="1"' . $attrs . '>';
    $html .= '<section>' . rs_blog_metro_html(40) . '</section>';
    ob_start();
    get_sidebar();
    $html .= ob_get_clean();
    $html .= '</div>';

    return $html;
}, 10);

/** Ensure archive query can feed enough posts for the mosaic. */
add_action('pre_get_posts', static function ($q) {
    if (is_admin() || !$q instanceof WP_Query || !$q->is_main_query()) {
        return;
    }
    if (!$q->is_home() || $q->is_front_page()) {
        return;
    }
    $q->set('posts_per_page', 40);
    $q->set('ignore_sticky_posts', true);
});

add_shortcode('rs_blog_teaser', static function ($atts = []) {
    $atts = shortcode_atts([
        'limit' => '9',
        'title' => 'Blog',
        'subtitle' => 'Porady, zdjęcia z terenu i historie z Retriever Shop.',
        'more' => 'Zobacz wszystkie wpisy',
    ], $atts, 'rs_blog_teaser');

    $q = new WP_Query([
        'post_type' => 'post',
        'post_status' => 'publish',
        'posts_per_page' => max(1, min(12, (int) $atts['limit'])),
        'ignore_sticky_posts' => true,
    ]);
    if (!$q->have_posts()) {
        return '';
    }

    // Male kafle ze strony Blog, ulozone w karuzele.
    $cards = '';
    foreach (rs_blog_tiles($q) as $t) {
        $cards .= rs_blog_tile_html($t, 'small');
    }
    return '<section class="rs-blog-teaser" aria-label="Blog">'
        . '<header class="rs-blog-teaser__head">'
        . '<div><h2 class="rs-blog-teaser__title">' . esc_html($atts['title']) . '</h2>'
        . '<p class="rs-blog-teaser__sub">' . esc_html($atts['subtitle']) . '</p></div>'
        . '<a class="rs-blog-teaser__btn" href="' . esc_url(rs_blog_url()) . '">' . esc_html($atts['more']) . '</a>'
        . '</header>'
        . '<div class="rs-blog-rail" data-rs-blog-rail>'
        . '<button type="button" class="rs-home-rail__nav rs-home-rail__nav--prev" aria-label="Poprzednie wpisy" data-dir="-1">‹</button>'
        . '<div class="rs-blog-rail__track">' . $cards . '</div>'
        . '<button type="button" class="rs-home-rail__nav rs-home-rail__nav--next" aria-label="Następne wpisy" data-dir="1">›</button>'
        . '</div></section>';
});

add_action('wp_head', static function () {
    if (is_admin()) {
        return;
    }
    echo '<style id="rs-blog-css">
/* Homepage teaser */
.rs-blog-teaser{width:100%;max-width:1290px;margin:0 auto;color:var(--rs-ink,#1A3333)}
.rs-blog-teaser__head{display:flex;align-items:center;justify-content:space-between;gap:16px 24px;margin:0 0 28px}
.rs-blog-teaser__title{margin:0 0 6px;font-family:Poppins,sans-serif;font-size:clamp(30px,3.4vw,40px);font-weight:700;line-height:1.2;color:var(--rs-forest,#17383E)}
.rs-blog-teaser__sub{margin:0;font-size:16px;line-height:1.5;color:var(--rs-muted,#5A6B6B)}
.rs-blog-teaser__btn{flex:0 0 auto;display:inline-block;padding:15px 30px;border-radius:25px;background:var(--rs-accent,#B04C30);color:var(--rs-on-accent,#FFFCFA);font-weight:500;line-height:1.5;text-decoration:none;transition:background-color .25s ease,transform .25s ease,box-shadow .25s ease}
.rs-blog-teaser__btn:hover{background:#8A3820;color:var(--rs-on-accent,#FFFCFA);transform:translateY(-2px);box-shadow:0 10px 22px rgba(23,56,62,.24)}
.rs-blog-teaser__btn:focus-visible{outline:2px solid var(--rs-accent,#B04C30);outline-offset:3px}
.rs-blog-rail{position:relative;margin:-18px -20px -34px}
.rs-blog-rail__track{display:grid;grid-auto-flow:column;grid-auto-columns:calc((100% - 24px)/3);gap:12px;padding:18px 20px 34px;overflow-x:auto;scroll-snap-type:x mandatory;scroll-padding:0 20px;scrollbar-width:none;cursor:grab}
.rs-blog-rail__track::-webkit-scrollbar{display:none}
.rs-blog-rail__track.is-dragging{cursor:grabbing;scroll-snap-type:none}
.rs-blog-rail .rs-metro__item{aspect-ratio:1.42;height:auto;scroll-snap-align:start;user-select:none}
.rs-blog-rail .rs-home-rail__nav{top:calc(50% - 8px)}
.rs-blog-rail .rs-home-rail__nav--prev{left:6px}
.rs-blog-rail .rs-home-rail__nav--next{right:6px}
.rs-blog-rail .rs-home-rail__nav[disabled]{opacity:0!important;pointer-events:none}
@media (max-width:900px){.rs-blog-rail__track{grid-auto-columns:calc((100% - 12px)/2)}.rs-blog-rail .rs-metro__excerpt{display:none}}
@media (max-width:640px){.rs-blog-rail__track{grid-auto-columns:84%}}
@media (max-width:640px){.rs-blog-teaser__head{flex-direction:column;text-align:center}}
@media (prefers-reduced-motion:reduce){.rs-blog-teaser__btn{transition:none}.rs-blog-teaser__btn:hover{transform:none}}

/* Metro blocks: A large+stack | B mirror | C three squares */
.rs-metro{max-width:1200px;margin:0 auto 48px;padding:8px 20px 24px;display:flex;flex-direction:column;gap:12px}
.rs-metro__block--a,.rs-metro__block--b{
  display:grid;
  grid-template-columns:2fr 1fr;
  gap:12px;
  /* wysokość = szerokość dużej (2/3 kontenera) → kwadrat */
  --rs-metro-h:calc((min(1200px, 100vw) - 40px - 12px) * 2 / 3);
  height:var(--rs-metro-h);
  max-height:560px;
}
.rs-metro__block--b{grid-template-columns:1fr 2fr}
.rs-metro__stack{display:grid;grid-template-rows:1fr 1fr;gap:12px;min-height:0}
.rs-metro__block--c{
  display:grid;
  grid-template-columns:repeat(3,minmax(0,1fr));
  gap:12px;
}
.rs-metro__block--c .rs-metro__item{aspect-ratio:1}
.rs-metro__item{
  position:relative;display:block;overflow:hidden;border-radius:14px;
  text-decoration:none;color:var(--rs-on-dark,#FFFCFA);min-height:0;height:100%;
  box-shadow:0 10px 28px rgba(26,51,51,.12);
}
.rs-metro__bg{
  position:absolute;inset:0;
  background-size:cover;background-position:center;
  transform:scale(1.02);transition:transform .55s cubic-bezier(.22,1,.36,1);
}
.rs-metro__item:hover .rs-metro__bg{transform:scale(1.08)}
.rs-metro__shade{
  position:absolute;inset:0;
  background:linear-gradient(180deg,rgba(23,56,62,.15) 10%,rgba(23,56,62,.72) 100%);
}
.rs-metro__item:hover .rs-metro__shade{
  background:linear-gradient(180deg,rgba(16,41,46,.4) 0%,rgba(16,41,46,.8) 45%,rgba(16,41,46,.93) 100%);
}
.rs-metro__content{
  position:absolute;left:0;right:0;bottom:0;z-index:2;
  display:flex;flex-direction:column;gap:6px;padding:16px;
}
.rs-metro__date{font-size:12px;opacity:.85}
.rs-metro__title{
  font-family:Poppins,sans-serif;font-weight:700;line-height:1.25;
  font-size:clamp(14px,1.4vw,22px);
  display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;
}
.rs-metro__excerpt{
  font-size:13px;line-height:1.4;opacity:0;max-height:0;overflow:hidden;
  transition:opacity .3s ease,max-height .3s ease;
}
.rs-metro__item:is(:hover,:focus-visible){color:var(--rs-on-dark,#FFFCFA)}
.rs-metro__item:hover .rs-metro__date{opacity:1}
.rs-metro__item:hover .rs-metro__excerpt{opacity:1;max-height:4.5em}
@media (max-width:900px){
  .rs-metro__block--a,.rs-metro__block--b{
    --rs-metro-h:calc((100vw - 40px - 12px) * 2 / 3);
    max-height:420px;
  }
  .rs-metro__block--c{grid-template-columns:1fr; }
  .rs-metro__block--c .rs-metro__item{aspect-ratio:16/10}
  .rs-metro__excerpt{opacity:.9;max-height:2.8em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
}
@media (max-width:640px){
  .rs-metro__block--a,.rs-metro__block--b{
    grid-template-columns:1fr;
    height:auto;
    max-height:none;
  }
  .rs-metro__block--a .rs-metro__item--large,
  .rs-metro__block--b .rs-metro__item--large{aspect-ratio:1}
  .rs-metro__stack{grid-template-rows:none;grid-template-columns:1fr 1fr}
  .rs-metro__stack .rs-metro__item{aspect-ratio:1}
  .rs-metro__stack .rs-metro__excerpt{display:none}
}
body.blog #main-container,
body.home.blog #main-container,
body.page-id-5913 #main-container,
body.page-slug-blog #main-container{background:var(--rs-surface-alt,#EEF2F1)}
body.blog .rs-blog-archive{width:100%}

/* Blog image standard: 1:1 / 1200px derivatives */
.rs-metro__bg{background-size:cover;background-position:center}
.single-post .rs-blog-img,
.single-post figure.rs-blog-img,
.single-post .wp-block-image.rs-blog-img{
  margin:1.25rem auto;max-width:min(100%,720px);
}
.single-post .rs-blog-img img,
.single-post figure.rs-blog-img img{
  width:100%;height:auto;aspect-ratio:1/1;object-fit:cover;
  border-radius:12px;display:block;
}
.single-post .rs-blog-img figcaption{
  margin-top:.5rem;font-size:13px;line-height:1.4;color:var(--rs-muted,#5A6B6B);text-align:center;
}
</style>';
}, 40);

add_action('wp_footer', static function () {
    if (is_admin() || !is_front_page()) {
        return;
    }
    echo '<script id="rs-blog-rail-js">
document.querySelectorAll("[data-rs-blog-rail]").forEach(function(rail){
  var t=rail.querySelector(".rs-blog-rail__track"), nav=rail.querySelectorAll("button[data-dir]");
  if(!t.children.length) return;
  function step(){ return t.children[0].offsetWidth+12; }
  function state(){
    nav[0].disabled=t.scrollLeft<4;
    nav[1].disabled=t.scrollLeft>t.scrollWidth-t.clientWidth-4;
  }
  nav.forEach(function(b){ b.addEventListener("click", function(){
    var calm=window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    t.scrollBy({left:step()*b.dataset.dir, behavior:calm?"auto":"smooth"});
  }); });
  t.addEventListener("scroll", state, {passive:true});
  window.addEventListener("resize", state, {passive:true});
  state();
  var down=false, moved=false, x=0, left=0;
  t.addEventListener("dragstart", function(e){ e.preventDefault(); });
  t.addEventListener("pointerdown", function(e){
    if(e.pointerType!=="mouse" || e.button) return;
    down=true; moved=false; x=e.clientX; left=t.scrollLeft;
  });
  window.addEventListener("pointermove", function(e){
    if(!down) return;
    if(!moved && Math.abs(e.clientX-x)<5) return;
    moved=true; t.classList.add("is-dragging"); t.scrollLeft=left-(e.clientX-x);
  });
  window.addEventListener("pointerup", function(){
    if(!down) return;
    down=false;
    if(moved){
      t.scrollTo({left:Math.round(t.scrollLeft/step())*step(), behavior:"smooth"});
      setTimeout(function(){ t.classList.remove("is-dragging"); moved=false; }, 450);
    }
  });
  t.addEventListener("click", function(e){ if(moved) e.preventDefault(); }, true);
});
</script>';
}, 31);
