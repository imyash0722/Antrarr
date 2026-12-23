# Contributing to Antrarr

Contributions are welcome!

## Local Setup

```bash
git clone https://github.com/imyash0722/Antrarr.git
cd Antrarr
pip install -r requirements.txt
cp config.example.json config.local.json
```

Make sure `ffmpeg`, `flac`, and `metaflac` are installed on your system.

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## Security Rules
- **Never commit credentials**, API tokens, Navidrome databases, or state files (`config.json`, `users.json`, `flac_state.json`, etc.).
- Keep all tests self-contained using temporary directories and mocked upstream HTTP APIs.

## Pull Requests
- Keep commits scoped and descriptive (`feat(...)`, `fix(...)`, `docs(...)`).
- Ensure CI passes before requesting review.
