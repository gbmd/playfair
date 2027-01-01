# Development

```bash
uv venv -p 3.13 .venv
VIRTUAL_ENV=.venv uv pip install -r requirements_test.txt
.venv/bin/ruff check custom_components scripts tests
.venv/bin/python -m pytest
```

CI runs hassfest, the HACS validation and these tests on every push and pull
request.

The tests use responses recorded from a real klang mr3, stored under
`tests/fixtures`, and Play-Fi frames captured off the wire (`tests/test_playfi.py`).
See [PROTOCOL.md](PROTOCOL.md) for the speaker's network interfaces,
[PLAYFI_CONTROL.md](PLAYFI_CONTROL.md) for the Play-Fi protocol and
[PLAYFI_QUERIES.md](PLAYFI_QUERIES.md) for the control queries.

`scripts/probe_playfi.py` sends single Play-Fi queries to a real speaker, to
check them on a new model. It only prints them unless `--send` is given.

[LIVE_TESTS.md](LIVE_TESTS.md) lists what still has to be tried on real
speakers, and how.

To add a speaker model, see [ADDING_A_DEVICE.md](ADDING_A_DEVICE.md).
