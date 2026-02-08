from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file="config/.env", env_file_encoding="utf-8", extra="ignore")

    api_key: str = Field(default="change-me", alias="API_KEY")
    webgpt_model: str = Field(default="chatgpt-web", alias="WEBGPT_MODEL")

    chatgpt_url: str = Field(default="https://chatgpt.com/", alias="CHATGPT_URL")
    chatgpt_timeout_seconds: int = Field(default=120, alias="CHATGPT_TIMEOUT_SECONDS")
    chatgpt_auth_check_timeout_seconds: int = Field(default=20, alias="CHATGPT_AUTH_CHECK_TIMEOUT_SECONDS")
    chatgpt_poll_interval_seconds: float = Field(default=1.0, alias="CHATGPT_POLL_INTERVAL_SECONDS")
    chatgpt_stable_seconds: float = Field(default=2.0, alias="CHATGPT_STABLE_SECONDS")
    request_dedupe_window_seconds: int = Field(default=20, alias="REQUEST_DEDUPE_WINDOW_SECONDS")
    chatgpt_cookie_file: str = Field(default="config/.chatgpt_cookies.json", alias="CHATGPT_COOKIE_FILE")

    chatgpt_headless: bool = Field(default=False, alias="CHATGPT_HEADLESS")
    chatgpt_browser_channel: str = Field(default="", alias="CHATGPT_BROWSER_CHANNEL")
    chatgpt_user_data_dir: str = Field(default=".playwright-profile", alias="CHATGPT_USER_DATA_DIR")
    chatgpt_reset_to_home_each_request: bool = Field(
        default=True,
        alias="CHATGPT_RESET_TO_HOME_EACH_REQUEST",
    )
    chatgpt_window_width: int = Field(default=1366, alias="CHATGPT_WINDOW_WIDTH")
    chatgpt_window_height: int = Field(default=900, alias="CHATGPT_WINDOW_HEIGHT")

    chatgpt_input_selectors: str = Field(
        default=(
            "#prompt-textarea,"
            "textarea,"
            "[data-testid='composer'] textarea,"
            "[role='textbox'][contenteditable='true'],"
            "[contenteditable='true']"
        ),
        alias="CHATGPT_INPUT_SELECTORS",
    )
    chatgpt_send_button_selectors: str = Field(
        default=(
            "button[data-testid='send-button'],"
            "button[aria-label*='Send'],"
            "button[aria-label*='发送'],"
            "button:has([data-testid='send-icon'])"
        ),
        alias="CHATGPT_SEND_BUTTON_SELECTORS",
    )
    chatgpt_assistant_message_selector: str = Field(
        default="[data-message-author-role='assistant']",
        alias="CHATGPT_ASSISTANT_MESSAGE_SELECTOR",
    )


settings = Settings()
