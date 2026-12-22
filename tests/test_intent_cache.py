import pytest

from api import intent_classifier
from api.cache_manager import cache_manager

GOOD = '```json\n{"intent_type": "conversation", "interaction_style": "interactive", "emotional_tone": "seeking_connection", "specific_request": "talk to Avery", "confidence": 0.95}\n```'


@pytest.fixture(autouse=True)
def clear_cache():
    cache_manager.invalidate_llm_responses()
    yield
    cache_manager.invalidate_llm_responses()


@pytest.fixture
def fake_gemini(monkeypatch):
    calls = []
    responses = []

    def fake_generate_text(prompt, **kwargs):
        calls.append(prompt)
        return responses.pop(0) if responses else GOOD

    monkeypatch.setattr(intent_classifier, "generate_text", fake_generate_text)
    return calls, responses


def test_repeat_request_hits_cache(fake_gemini):
    calls, _ = fake_gemini
    first = intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "Avery")
    second = intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "Avery")
    assert first == second
    assert first["intent_type"] == "conversation"
    assert len(calls) == 1


def test_cached_result_is_a_copy(fake_gemini):
    first = intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "Avery")
    first["intent_type"] = "mutated"
    second = intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "Avery")
    assert second["intent_type"] == "conversation"


def test_different_input_misses_cache(fake_gemini):
    calls, _ = fake_gemini
    intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "Avery")
    intent_classifier.classify_intent_with_gemini("I want to talk to Avery", "College")
    intent_classifier.classify_intent_with_gemini("Show me the beach", "Avery")
    assert len(calls) == 3


def test_unparseable_response_is_not_cached(fake_gemini):
    calls, responses = fake_gemini
    responses.append("sorry, I can't help with that")
    fallback = intent_classifier.classify_intent_with_gemini("hello", "Avery")
    assert fallback["confidence"] == 0.5
    good = intent_classifier.classify_intent_with_gemini("hello", "Avery")
    assert good["intent_type"] == "conversation"
    assert len(calls) == 2
