"""
auth.py – Google OAuth2 authentication for Gmail and Google Sheets.

On first run, a browser window opens so the user can authorize access.
The resulting token is cached in GOOGLE_TOKEN_FILE so subsequent runs
are fully automatic.
"""

import os
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

# Read-only Gmail + full Sheets access
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]


def get_credentials(
    credentials_file: str | None = None,
    token_file: str | None = None,
) -> Credentials:
    """Return valid Google OAuth2 credentials, refreshing or re-authorizing as needed.

    Args:
        credentials_file: Path to the OAuth2 client-secrets JSON file downloaded
            from the Google Cloud Console.  Defaults to the value of the
            ``GOOGLE_CREDENTIALS_FILE`` environment variable, falling back to
            ``credentials.json`` in the current directory.
        token_file: Path where the cached token is stored.  Defaults to the
            value of the ``GOOGLE_TOKEN_FILE`` environment variable, falling
            back to ``token.json`` in the current directory.

    Returns:
        A valid :class:`google.oauth2.credentials.Credentials` object.

    Raises:
        FileNotFoundError: If *credentials_file* does not exist.
    """
    credentials_file = credentials_file or os.getenv(
        "GOOGLE_CREDENTIALS_FILE", "credentials.json"
    )
    token_file = token_file or os.getenv("GOOGLE_TOKEN_FILE", "token.json")

    creds: Credentials | None = None

    if Path(token_file).exists():
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not Path(credentials_file).exists():
                raise FileNotFoundError(
                    f"Google credentials file not found: {credentials_file}\n"
                    "Download it from the Google Cloud Console and save it as "
                    f"'{credentials_file}'."
                )
            flow = InstalledAppFlow.from_client_secrets_file(credentials_file, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(token_file, "w") as token:
            token.write(creds.to_json())

    return creds
