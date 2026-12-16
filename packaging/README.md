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
two macOS zips (Apple silicon and Intel). When a release is published, the files and their
checksums are attached to it. The packages are not signed, so Windows and macOS warn at the first start. A package does
not update itself: download the newer one from the releases page.
