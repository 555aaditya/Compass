from sqlalchemy.orm import Session

from app.models import UserSetting
from app.services.job_matching.preferences import Preferences


def base_preferences() -> Preferences:
    from app.core.config import get_settings
    return Preferences.from_yaml(get_settings().preferences_path)


def load_preferences(db: Session) -> Preferences:
    """config/preferences.yml, then anything saved from the dashboard on top."""
    row = db.get(UserSetting, "preferences")
    return Preferences.from_dict({**base_preferences().to_dict(), **(row.value if row else {})})


def save_preferences(db: Session, data: dict) -> Preferences:
    prefs = Preferences.from_dict({**load_preferences(db).to_dict(), **data})  # saved whole, so it overrides the file
    row = db.get(UserSetting, "preferences")
    if row is None:
        db.add(UserSetting(key="preferences", value=prefs.to_dict()))
    else:
        row.value = prefs.to_dict()
    db.commit()
    return prefs
