import os
from supabase import Client, create_client
from core.config import settings

def get_supabase() -> Client:
    """
    Return a Supabase client instance.
    Picks the best available Supabase API key (service_role JWT, sb_secret_*, or anon JWT).
    Automatically trims whitespaces and surrounding quotes.
    """
    url = (settings.supabase_url or os.getenv("SUPABASE_URL", "")).strip().strip("'\"")
    
    srv_key = (
        settings.supabase_service_key
        or os.getenv("SUPABASE_SERVICE_KEY")
        or os.getenv("SUPABASE_KEY")
        or ""
    ).strip().strip("'\"")
    
    anon_key = (
        settings.supabase_anon_key
        or os.getenv("SUPABASE_ANON_KEY")
        or ""
    ).strip().strip("'\"")

    key = srv_key or anon_key
    client = create_client(url, key)

    # New Supabase secret/publishable keys (sb_secret_* / sb_publishable_*) are NOT JWTs.
    # Sending them in `Authorization: Bearer` causes PostgREST/Gateway to reject them;
    # they must only be sent via the `apikey` header.
    if key.startswith(("sb_secret_", "sb_publishable_")):
        client.options.headers.pop("Authorization", None)
        client.options.headers.pop("authorization", None)
        if hasattr(client, "auth") and hasattr(client.auth, "_headers"):
            client.auth._headers.pop("Authorization", None)
            client.auth._headers.pop("authorization", None)
        # Also clear headers on eagerly-created subclients (older supabase-py versions)
        for attr in ("_postgrest", "_storage", "_functions"):
            sub = getattr(client, attr, None)
            if sub is not None and hasattr(sub, "session") and hasattr(sub.session, "headers"):
                sub.session.headers.pop("Authorization", None)
                sub.session.headers.pop("authorization", None)

    return client



















