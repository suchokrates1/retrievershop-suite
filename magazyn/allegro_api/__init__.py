"""
Pakiet allegro_api - modularny klient API Allegro.

Moduły:
- core: Podstawowe funkcje HTTP, retry logic, rate limiting
- auth: Autoryzacja OAuth, refresh token
- offers: Pobieranie ofert
- messaging: Dyskusje, wątki, wiadomości
- billing: Wpisy billingowe, typy opłat
- shipping: Szacowanie kosztów wysyłki Allegro Smart
- attachments: Obsługa załączników
- tracking: Śledzenie przesyłek
"""

from .core import (
    ALLEGRO_USER_AGENT,
    AUTH_URL,
    API_BASE_URL,
    DEFAULT_TIMEOUT,
    MAX_RETRY_ATTEMPTS,
    MAX_BACKOFF_SECONDS,
)

from .auth import (
    get_access_token,
    refresh_token,
)

from .tokens import (
    get_allegro_token,
    refresh_allegro_token,
)

from .offers import (
    fetch_offers,
    fetch_product_listing,
)

from .messaging import (
    fetch_discussions,
    fetch_message_threads,
    fetch_discussion_issues,
    fetch_discussion_chat,
    fetch_thread_messages,
    send_thread_message,
    send_new_message,
    find_thread_id_for_login,
    send_discussion_message,
)

from .billing import (
    fetch_all_billing_entries,
    fetch_billing_entries,
    fetch_billing_types,
    get_order_billing_summary,
    get_period_ads_cost,
)

from .shipping import (
    estimate_allegro_shipping_cost,
    ALLEGRO_SMART_THRESHOLDS,
    ALLEGRO_SMART_SHIPPING_COSTS,
    DEFAULT_SHIPPING_COSTS,
)

from .attachments import (
    download_attachment,
    create_attachment_declaration,
    upload_attachment,
    upload_attachment_complete,
    download_issue_attachment,
    create_issue_attachment_declaration,
    upload_issue_attachment,
    upload_issue_attachment_complete,
)

from .tracking import (
    fetch_parcel_tracking,
)

from .refunds import (
    build_checkout_refund_details,
    build_partial_refund_details,
    build_refund_line_items,
    extract_return_bank_account,
    get_customer_return,
    get_checkout_form,
    get_cod_settlement_status,
    get_payment_operations,
    is_cod_not_paid_error,
    validate_return_for_refund,
    initiate_refund,
    ALLEGRO_RETURN_STATUS_DELIVERED,
    REFUNDABLE_STATUSES,
)

from .events import (
    fetch_order_events,
    fetch_event_stats,
    ACTIONABLE_EVENT_TYPES,
)

from .orders import (
    fetch_allegro_orders,
    fetch_allegro_order_detail,
    fetch_all_allegro_orders,
    parse_allegro_order_to_data,
    get_allegro_internal_status,
)

from .invoices import (
    upload_invoice_to_allegro,
)

from .fulfillment import (
    update_fulfillment_status,
    add_shipment_tracking,
    get_shipment_tracking_numbers,
    VALID_FULFILLMENT_STATUSES,
)

from .shipment_management import (
    get_delivery_services,
    create_shipment,
    get_create_command_status,
    wait_for_shipment_creation,
    get_shipment_details,
    get_shipment_label,
    cancel_shipment,
    get_cancel_command_status,
    invalidate_delivery_services_cache,
)

from .carriers import (
    fetch_carriers,
    resolve_carrier_id,
    DELIVERY_METHOD_TO_CARRIER,
    TRACKING_TO_INTERNAL,
    invalidate_carriers_cache,
)

__all__ = [
    "build_partial_refund_details",
    "build_refund_line_items",
    # Core
    "ALLEGRO_USER_AGENT",
    "AUTH_URL",
    "API_BASE_URL",
    "DEFAULT_TIMEOUT",
    "MAX_RETRY_ATTEMPTS",
    "MAX_BACKOFF_SECONDS",
    # Auth
    "get_access_token",
    "refresh_token",
    "get_allegro_token",
    "refresh_allegro_token",
    # Offers
    "fetch_offers",
    "fetch_product_listing",
    # Messaging
    "fetch_discussions",
    "fetch_message_threads",
    "fetch_discussion_issues",
    "fetch_discussion_chat",
    "fetch_thread_messages",
    "send_thread_message",
    "send_new_message",
    "find_thread_id_for_login",
    "send_discussion_message",
    # Billing
    "fetch_all_billing_entries",
    "fetch_billing_entries",
    "fetch_billing_types",
    "get_order_billing_summary",
    "get_period_ads_cost",
    # Shipping
    "estimate_allegro_shipping_cost",
    "ALLEGRO_SMART_THRESHOLDS",
    "ALLEGRO_SMART_SHIPPING_COSTS",
    "DEFAULT_SHIPPING_COSTS",
    # Attachments
    "download_attachment",
    "create_attachment_declaration",
    "upload_attachment",
    "upload_attachment_complete",
    "download_issue_attachment",
    "create_issue_attachment_declaration",
    "upload_issue_attachment",
    "upload_issue_attachment_complete",
    # Tracking
    "fetch_parcel_tracking",
    # Refunds
    "build_checkout_refund_details",
    "get_customer_return",
    "get_checkout_form",
    "get_cod_settlement_status",
    "get_payment_operations",
    "is_cod_not_paid_error",
    "extract_return_bank_account",
    "validate_return_for_refund",
    "initiate_refund",
    "ALLEGRO_RETURN_STATUS_DELIVERED",
    "REFUNDABLE_STATUSES",
    # Events
    "fetch_order_events",
    "fetch_event_stats",
    "ACTIONABLE_EVENT_TYPES",
    # Orders
    "fetch_allegro_orders",
    "fetch_allegro_order_detail",
    "fetch_all_allegro_orders",
    "parse_allegro_order_to_data",
    "get_allegro_internal_status",
    # Invoices
    "upload_invoice_to_allegro",
    # Fulfillment
    "update_fulfillment_status",
    "add_shipment_tracking",
    "get_shipment_tracking_numbers",
    "VALID_FULFILLMENT_STATUSES",
    # Shipment Management
    "get_delivery_services",
    "create_shipment",
    "get_create_command_status",
    "wait_for_shipment_creation",
    "get_shipment_details",
    "get_shipment_label",
    "cancel_shipment",
    "get_cancel_command_status",
    "invalidate_delivery_services_cache",
    # Carriers
    "fetch_carriers",
    "resolve_carrier_id",
    "DELIVERY_METHOD_TO_CARRIER",
    "TRACKING_TO_INTERNAL",
    "invalidate_carriers_cache",
]
