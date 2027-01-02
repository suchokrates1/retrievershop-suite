"""
Załączniki Allegro API - Centrum Wiadomości i Issues API.
"""

from .client import JSON_BETA, allegro_request


# ============================================================================
# ZALACZNIKI W CENTRUM WIADOMOSCI
# ============================================================================

def download_attachment(access_token: str, attachment_id: str) -> bytes:
    """
    Pobierz załącznik z Centrum Wiadomości Allegro.
    
    Args:
        access_token: Token dostępu Allegro
        attachment_id: ID załącznika (z pola attachment.url w wiadomości)
    
    Returns:
        bytes: Zawartość pliku
    """
    url = f"/messaging/message-attachments/{attachment_id}"
    response = allegro_request(
        "GET", url,
        endpoint="download_attachment",
        token=access_token,
        accept="*/*",
    )
    return response.content


def create_attachment_declaration(
    access_token: str, 
    filename: str, 
    size: int
) -> dict:
    """
    Utwórz deklarację załącznika przed jego przesłaniem.
    
    Args:
        access_token: Token dostępu Allegro
        filename: Nazwa pliku (z rozszerzeniem)
        size: Rozmiar pliku w bajtach
    
    Returns:
        dict: Odpowiedź z ID załącznika {"id": "..."}
    """
    payload = {
        "filename": filename,
        "size": size,
    }
    url = "/messaging/message-attachments"
    response = allegro_request(
        "POST", url,
        endpoint="create_attachment_declaration",
        repeatable=True,
        token=access_token,
        json=payload,
    )
    return response.json()


def upload_attachment(
    access_token: str, 
    attachment_id: str, 
    file_content: bytes,
    content_type: str
) -> dict:
    """
    Prześlij załącznik na serwery Allegro.
    
    Args:
        access_token: Token dostępu Allegro
        attachment_id: ID załącznika (z create_attachment_declaration)
        file_content: Zawartość pliku (binarna)
        content_type: Typ MIME (np. 'image/png', 'application/pdf')
    
    Returns:
        dict: Odpowiedź z ID załącznika {"id": "..."}
    
    Supported content types:
        - image/png
        - image/gif
        - image/bmp
        - image/tiff
        - image/jpeg
        - application/pdf
    """
    url = f"/messaging/message-attachments/{attachment_id}"
    response = allegro_request(
        "PUT", url,
        endpoint="upload_attachment",
        token=access_token,
        content_type=content_type,
        data=file_content,
    )
    return response.json()


def upload_attachment_complete(
    access_token: str,
    filename: str,
    file_content: bytes,
    content_type: str
) -> str:
    """
    Pełny proces przesyłania załącznika (deklaracja + upload).
    
    Args:
        access_token: Token dostępu Allegro
        filename: Nazwa pliku
        file_content: Zawartość pliku (binarna)
        content_type: Typ MIME
    
    Returns:
        str: ID załącznika gotowego do użycia w wiadomości
    """
    size = len(file_content)
    declaration = create_attachment_declaration(access_token, filename, size)
    attachment_id = declaration["id"]
    
    upload_attachment(access_token, attachment_id, file_content, content_type)
    
    return attachment_id


# ============================================================================
# ZALACZNIKI W DYSKUSJACH I REKLAMACJACH (ISSUES API)
# ============================================================================

def download_issue_attachment(access_token: str, attachment_id: str) -> bytes:
    """
    Pobierz załącznik z dyskusji/reklamacji (Issues API).
    
    Endpoint: GET /sale/issues/attachments/{attachmentId}
    
    Args:
        access_token: Token dostępu Allegro
        attachment_id: ID załącznika
    
    Returns:
        bytes: Zawartość pliku
    """
    url = f"/sale/issues/attachments/{attachment_id}"
    response = allegro_request(
        "GET", url,
        endpoint="download_issue_attachment",
        token=access_token,
        accept="*/*",
    )
    return response.content


def create_issue_attachment_declaration(
    access_token: str, 
    filename: str, 
    size: int
) -> dict:
    """
    Utwórz deklarację załącznika dla dyskusji/reklamacji (Issues API).
    
    Endpoint: POST /sale/issues/attachments
    
    Args:
        access_token: Token dostępu Allegro
        filename: Nazwa pliku (z rozszerzeniem)
        size: Rozmiar pliku w bajtach (max 2097152 = 2MB)
    
    Returns:
        dict: Odpowiedź z ID załącznika {"id": "..."}
    """
    payload = {
        "fileName": filename,
        "size": size,
    }
    url = "/sale/issues/attachments"
    response = allegro_request(
        "POST", url,
        endpoint="create_issue_attachment_declaration",
        repeatable=True,
        token=access_token,
        accept=JSON_BETA,
        json=payload,
    )
    return response.json()


def upload_issue_attachment(
    access_token: str, 
    attachment_id: str, 
    file_content: bytes,
    content_type: str
) -> dict:
    """
    Prześlij załącznik do dyskusji/reklamacji (Issues API).
    
    Endpoint: PUT /sale/issues/attachments/{attachmentId}
    
    Args:
        access_token: Token dostępu Allegro
        attachment_id: ID załącznika (z create_issue_attachment_declaration)
        file_content: Zawartość pliku (binarna)
        content_type: Typ MIME (np. 'image/png', 'application/pdf')
    
    Returns:
        dict: Odpowiedź (pusta)
    
    Supported content types:
        - image/png
        - image/gif
        - image/bmp
        - image/tiff
        - image/jpeg
        - application/pdf
    """
    url = f"/sale/issues/attachments/{attachment_id}"
    allegro_request(
        "PUT", url,
        endpoint="upload_issue_attachment",
        token=access_token,
        accept=JSON_BETA,
        content_type=content_type,
        data=file_content,
    )
    return {}


def upload_issue_attachment_complete(
    access_token: str,
    filename: str,
    file_content: bytes,
    content_type: str
) -> str:
    """
    Pełny proces przesyłania załącznika do dyskusji/reklamacji (Issues API).
    
    Args:
        access_token: Token dostępu Allegro
        filename: Nazwa pliku
        file_content: Zawartość pliku (binarna)
        content_type: Typ MIME
    
    Returns:
        str: ID załącznika gotowego do użycia w wiadomości
    """
    size = len(file_content)
    declaration = create_issue_attachment_declaration(access_token, filename, size)
    attachment_id = declaration["id"]
    
    upload_issue_attachment(access_token, attachment_id, file_content, content_type)
    
    return attachment_id
