<?php
/**
 * Plugin Name: Retriever Home Categories CSS
 * Description: Force 4-col category grid (avoids Custom CSS ">" entity escaping).
 */
if (!defined('ABSPATH')) {
    exit;
}
add_action('wp_head', function () {
    if (!is_front_page()) {
        return;
    }
    echo "<style id=\"rs-home-cats-grid\">\n";
    echo ".elementor-element-3a2c791 .e-con-inner:has(.karta){display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr))!important;gap:16px!important;}\n";
    echo ".elementor-element-3a2c791 a.karta.e-con{width:auto!important;max-width:none!important;flex:none!important;--width:100%!important;min-height:240px!important;}\n";
    echo ".elementor-element-3a2c791 a.karta.e-con:nth-child(9){grid-column:2!important;}\n";
    echo ".elementor-element-3a2c791 a.karta.e-con:nth-child(10){grid-column:3!important;}\n";
    echo "@media(max-width:1024px){.elementor-element-3a2c791 .e-con-inner:has(.karta){grid-template-columns:repeat(2,minmax(0,1fr))!important;}.elementor-element-3a2c791 a.karta.e-con:nth-child(9),.elementor-element-3a2c791 a.karta.e-con:nth-child(10){grid-column:auto!important;}}\n";
    echo "@media(max-width:480px){.elementor-element-3a2c791 .e-con-inner:has(.karta){gap:12px!important;}.elementor-element-3a2c791 a.karta.e-con{min-height:0!important;padding:14px 6px!important;}.elementor-element-3a2c791 .karta p{font-size:15px!important;line-height:1.3!important;margin:0!important;text-align:center;}}\n";
    echo ".elementor-element-3a2c791 .karta .ikona,.elementor-element-3a2c791 .karta .ikona .elementor-widget-container,.elementor-element-3a2c791 .karta .ikona img{width:140px!important;height:140px!important;max-width:140px!important;aspect-ratio:1/1!important;object-fit:contain!important;border-radius:50%!important;}\n";
    echo ".elementor-element-3a2c791 .karta .ikona{margin-left:auto!important;margin-right:auto!important;}\n";
    echo "@media(max-width:480px){.elementor-element-3a2c791 .karta .ikona,.elementor-element-3a2c791 .karta .ikona .elementor-widget-container,.elementor-element-3a2c791 .karta .ikona img{width:96px!important;height:96px!important;}}\n";
    echo "</style>\n";
}, 100);