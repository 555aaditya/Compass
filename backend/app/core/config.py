"""Application settings, loaded from environment / .env. Every integration is optional."""
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    app_env: str = "development"
    database_url: str = f"sqlite:///{REPO_ROOT / 'data' / 'compass.db'}"

    # Candidate knowledge base: the Resume Wiki inside a local Quant-Journal checkout.
    wiki_path: Path = Path("~/Documents/GitHub/Quant-Journal/V2.0/10-Resume-Wiki").expanduser()
    # Wiki pages that describe the product itself, never the candidate (product_context).
    wiki_product_context_pages: list[str] = Field(default_factory=lambda: ["projects/compass.md"])

    master_resume_path: Path = REPO_ROOT / "resumes" / "master" / "main.tex"
    generated_resumes_path: Path = REPO_ROOT / "resumes" / "generated"

    preferences_path: Path = REPO_ROOT / "config" / "preferences.yml"
    company_tiers_path: Path = REPO_ROOT / "config" / "company_tiers.yml"
    boards_path: Path = REPO_ROOT / "config" / "boards.json"   # written by `discover`
    skills_extra_path: Path = REPO_ROOT / "config" / "skills.yml"
    claim_overrides_path: Path = REPO_ROOT / "resumes" / "claim_overrides.json"

    github_token: str = ""

    # job-search APIs (all optional; a source without its key is skipped)
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    jooble_api_key: str = ""
    careerjet_affid: str = ""
    careerjet_referer: str = "https://555aaditya.github.io/Compass/"   # Careerjet rejects calls without a Referer
    jsearch_api_key: str = ""          # RapidAPI key for JSearch (Google for Jobs data); paid beyond the free tier
    adzuna_max_requests: int = 20      # requests per scan; scans run twice a day
    jooble_max_requests: int = 10
    careerjet_max_requests: int = 10
    jsearch_max_requests: int = 3      # keep inside the free monthly quota

    # job-alert mailbox (IMAP). Read-only: nothing is deleted or marked.
    jobmail_imap_host: str = ""
    jobmail_imap_port: int = 993
    jobmail_user: str = ""
    jobmail_password: str = ""
    jobmail_folder: str = "INBOX"
    jobmail_days: int = 14

    # the jobs page: encrypted with this password; your Applied / Remove marks come back in this file
    page_password: str = ""
    page_repo: str = "555aaditya/Compass"
    feedback_path: Path = REPO_ROOT / "data" / "feedback.enc.json"

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    email_address: str = ""
    email_password: str = ""
    email_to: str = ""
    whatsapp_enabled: bool = False
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_to: str = ""

    workday_pause_seconds: float = 15.0   # pause between Workday requests (they rate-limit)
    scan_workers: int = 8                 # boards fetched in parallel (a shared per-host throttle keeps each host polite)
    workday_total_minutes: float = 30.0   # time budget for all Workday companies per scan, shared between them
    workday_give_up_after: int = 3        # skip the remaining Workday companies after this many in a row are refused with 429
    workday_max_details: int = 40         # job-detail requests per Workday company per scan; the rest continue next scan
    job_scan_interval_hours: int = 12
    wiki_sync_interval_hours: int = 24
    scheduler_enabled: bool = True

    minimum_match_score: int = 70
    job_freshness_days: int = 14
    auto_generate_resumes: bool = True
    require_resume_approval: bool = True

    @field_validator("wiki_path", "master_resume_path", "generated_resumes_path", "claim_overrides_path", "skills_extra_path", "preferences_path", "boards_path", "feedback_path", "company_tiers_path", mode="after")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        v = v.expanduser()
        return v if v.is_absolute() else (REPO_ROOT / v).resolve()

    def redacted(self) -> dict:
        secret = {"github_token", "telegram_bot_token", "email_password", "whatsapp_access_token", "adzuna_app_key",
                  "jooble_api_key", "jsearch_api_key", "jobmail_password", "careerjet_affid", "page_password"}
        out = {}
        for k, v in self.model_dump().items():
            out[k] = ("***" if v else "") if k in secret else str(v) if isinstance(v, Path) else v
        return out


@lru_cache
def get_settings() -> Settings:
    return Settings()
