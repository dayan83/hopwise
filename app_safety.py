"""Local startup checks only: no clients, credential echoes or API requests."""

import os
from pathlib import Path

from dotenv import load_dotenv

from destination_policy import DestinationRequestPolicy
from ptv import PTVConfig
from usage_controls import UsageLimits
from model_safety import validate_model


def validate_startup():
    """Validate configuration before accepting passenger questions.

    Environment variables continue to take precedence over the local .env.
    This checks presence/structure, not whether providers accept the credentials.
    """
    load_dotenv(Path(__file__).with_name(".env"), override=False)
    PTVConfig.from_env()
    missing = [name for name in ("OPENAI_API_KEY", "OPENAI_MODEL")
               if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError("Missing required environment variables: " + ", ".join(missing))
    validate_model(os.environ["OPENAI_MODEL"])
    DestinationRequestPolicy.from_env()
    UsageLimits.from_env()
    if not Path(__file__).with_name("data").joinpath("city_direction_reference.json").is_file():
        raise ValueError("Required city direction reference data is unavailable")
