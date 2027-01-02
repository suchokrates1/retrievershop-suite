"""
Sledzenie przesylek Allegro API.
"""

from .client import allegro_request


def fetch_parcel_tracking(access_token: str, carrier_id: str, waybills: list[str]) -> dict:
    """
    Pobierz historię śledzenia przesyłek dla podanych numerów listów przewozowych.
    
    Endpoint: GET /order/carriers/{carrierId}/tracking
    
    Args:
        access_token: Token dostępu Allegro OAuth
        carrier_id: Identyfikator przewoźnika (np. "ALLEGRO", "INPOST", "DPD", "POCZTA_POLSKA")
        waybills: Lista numerów listów przewozowych (max 20)
    
    Returns:
        dict: Historia statusów przesyłek.
        API Allegro może zwrócić format historyczny (`events`) albo nowszy (`statuses`).
        Przykładowe payloady:
        {
            "carrierId": "ALLEGRO",
            "waybills": [
                {
                    "waybill": "123456789",
                    "events": [
                        {
                            "occurredAt": "2024-01-15T10:30:00Z",
                            "type": "DELIVERED",
                            "description": "Przesyłka dostarczona"
                        }
                    ]
                    # lub:
                    # "statuses": [
                    #   {
                    #       "occurredAt": "2024-01-15T10:30:00Z",
                    #       "status": "IN_TRANSIT",
                    #       "description": "Picked up from sender"
                    #   }
                    # ]
                }
            ]
        }
    
    Raises:
        ValueError: Jeśli podano więcej niż 20 numerów przesyłek
        HTTPError: Jeśli żądanie API nie powiodło się
    
    Example:
        >>> tracking = fetch_parcel_tracking(token, "INPOST", ["123456789012"])
        >>> for waybill_data in tracking["waybills"]:
        ...     print(f"Waybill: {waybill_data['waybill']}")
        ...     for event in waybill_data.get("events", []):
        ...         print(f"  {event['occurredAt']}: {event['type']}")
        ...     for status in waybill_data.get("statuses", []):
        ...         print(f"  {status['occurredAt']}: {status['status']}")
    """
    if len(waybills) > 20:
        raise ValueError("Maksymalnie 20 numerów przesyłek na jedno żądanie")
    
    if not waybills:
        return {"carrierId": carrier_id, "waybills": []}
    
    params = [("waybill", wb) for wb in waybills]
    
    url = f"/order/carriers/{carrier_id}/tracking"
    
    response = allegro_request(
        "GET", url,
        endpoint="parcel_tracking",
        token=access_token,
        params=params,
    )
    
    return response.json()
