# Contributing

## Filing a bug

Open an issue in this repository with what happened, what you expected, and how to reproduce it (including any error output).

## Roadmap

The public roadmap lives in pinned issue #250 and is updated automatically every day. Comment on that issue to ask about an item or suggest a new one; bugs belong in their own issue.

## Pull requests and closing issues

An issue is closed automatically when the pull request that fixes it merges with `Fixes #N` in its description. The pull request template starts with `Fixes #`: fill in the issue number, or delete that line when there is no linked issue.

## Running the tests

Requires Python 3.12+ with `pytest` and `PyJWT`:

```sh
python3 -m pytest -q tests
```
