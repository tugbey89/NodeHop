# Packages

`nodehop.spec` builds a standalone NodeHop with PyInstaller (Python and all libraries included):

```bash
pip install -r requirements.txt pyinstaller    # macOS: also pillow
python -m PyInstaller --noconfirm packaging/nodehop.spec
dist/NodeHop/NodeHop --self-test
```

`--self-test` opens the window with throw-away settings, loads the terminal page and quits
(exit code 0 = fine).

On GitHub, the **Packages** workflow builds and self-tests a Linux AppImage, a Windows zip and
two macOS zips (Apple silicon and Intel). When a release is published, the packages that built
are attached to it with their checksums. If one does not build (for example, no free runner for
that system), the others are attached anyway and the run fails: **Re-run failed jobs** builds the
missing one and attaches it, with the checksums of all of them. The packages are not signed, so
Windows and macOS warn at the first start. A package does not update itself: download the newer
one from the releases page.
