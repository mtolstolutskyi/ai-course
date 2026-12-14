import datetime
import os

import pytest

pytestmark = pytest.mark.live


@pytest.mark.skipif(os.getenv("LIVE_TESTS") != "1", reason="справжня модель лише з LIVE_TESTS=1")
def test_real_model_extracts_one_case():
    from app import settings as config
    from app.models import AnalyzeIn
    from app.service import Service
    os.environ["LLM_PROVIDER"] = "openai"
    service = Service(config.reset())
    payload = AnalyzeIn(subject="ai", posted=datetime.date.today(),
                        text="Практична робота 4: звіт прикріпити в Classroom до 28.12.")
    extraction, origin = service.process(sorted(set(service.settings.access_tokens.values()))[0], payload, "live")
    assert origin == "main"
    assert extraction.tasks[0].work_numbers == [4]
