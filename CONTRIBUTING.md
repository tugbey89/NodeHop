# Contributing

Bug reports and pull requests are welcome.

## Branches

- `master` is what users run: installed copies update themselves from it. Only finished,
  tested changes go there.
- `dev` is for development. Please open pull requests against `dev`.

## Running and testing

Start NodeHop as described in the [README](README.md#-quick-start). A local test server
(`start_test_server.sh`) replaces a real cluster.

Run each test file on its own, without a display:

```bash
for t in tests/test_*.py; do QT_QPA_PLATFORM=offscreen .venv/bin/python tests/run.py "$t"; done
```

The tests use a temporary settings folder and never the real password vault. The same tests run
on GitHub for every push and pull request.

## Packages

`packaging/nodehop.spec` builds a standalone folder with PyInstaller; see
[packaging/README.md](packaging/README.md).

## License

Contributions are made under the license of the project, GPL-3.0-or-later. Please do not add
code or images whose license does not allow that; list new third-party files in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
