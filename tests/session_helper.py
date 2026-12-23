"""Authenticate real ASGI clients against a temporary database."""
import os


async def sign_in(client, main):
    response = await client.post("/login", data={
        "username": os.getenv("SITE_USERNAME", "").strip() or "admin",
        "password": main.SITE_PASSWORD,
    })
    assert response.status_code == 303 and "jungle_session" in client.cookies
