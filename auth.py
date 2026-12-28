"""Google sign-in with an email allow list. AUTH_MODE=off works only on localhost."""
import os
from urllib.parse import urlparse
import streamlit as st
import ui


def local(url):
    return urlparse(url or "").hostname in ("localhost", "127.0.0.1")


def allowed(email, verified):
    emails = {e.strip().lower() for e in os.getenv("ALLOWED_EMAILS", "").split(",") if e.strip()}
    return bool(email) and verified is not False and email.lower() in emails


def require_login():
    """Stops the page unless the visitor is allowed. Runs before any data or button."""
    if os.getenv("AUTH_MODE", "google").lower() == "off":
        if local(st.context.url):
            return
        st.error("AUTH_MODE=off is allowed only on localhost. Set up Google sign-in.")
        st.stop()
    try:
        signed_in = st.user.is_logged_in
    except AttributeError:
        st.error("Google sign-in is not set up (.streamlit/secrets.toml). "
                 "On your own computer, put AUTH_MODE=off in .env.")
        st.stop()
    if not signed_in:
        ui.login_screen()
        st.button("Sign in with Google", on_click=st.login, type="primary", width="stretch")
        st.stop()
    if not allowed(st.user.get("email"), st.user.get("email_verified")):
        st.error("This account is not allowed.")
        st.button("Sign out", on_click=st.logout)
        st.stop()
    st.sidebar.button("Sign out", on_click=st.logout)