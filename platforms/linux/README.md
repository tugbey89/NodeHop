# NodeHop on Linux

```bash
./platforms/linux/run.sh
```

Install a launcher in the application menu (and icons in the hicolor theme):

```bash
./platforms/linux/install_desktop.sh
```

`./run.sh` at the repo root still works; it forwards to `platforms/linux/run.sh` so launchers
installed before this move keep opening the app.
