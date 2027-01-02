"""Tests in tests/ha need Home Assistant, which is in the dependency group "ha"."""
from importlib.util import find_spec

collect_ignore = [] if find_spec("pytest_homeassistant") else ["ha"]
