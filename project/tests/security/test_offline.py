import httpx
import pytest


def test_tests_do_not_reach_network():
    with pytest.raises(RuntimeError, match="мережу"):
        httpx.get("https://generativelanguage.googleapis.com", timeout=2)
