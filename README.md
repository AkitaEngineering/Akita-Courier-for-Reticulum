# Akita Courier for Reticulum

Akita Courier sends files directly between devices on [Reticulum](https://reticulum.network/). Drag a file into the desktop app or use the command line on a headless node. If the link drops, send the same file again to resume from the last saved checkpoint.

![Akita Courier desktop window showing file selection, the receiver address field, and transfer activity](docs/desktop.png)

## Install and launch

Use Python 3.9 or later for the desktop app. Clone the [Akita Courier repository](https://github.com/AkitaEngineering/Akita-Courier-for-Reticulum) and switch to its directory.

```bash
git clone https://github.com/AkitaEngineering/Akita-Courier-for-Reticulum.git
cd Akita-Courier-for-Reticulum
```

### Linux and macOS

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
python akita_courier.py
```

### Windows PowerShell

```powershell
py -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe akita_courier.py
```

### Startup options

Running without arguments opens the desktop app. You can also use `python akita_courier.py gui`. For a headless installation, only the Reticulum dependency is required. Install it with `python -m pip install "rns>=1.3.5"` and use the `send` or `receive` command.

Both devices need working Reticulum interfaces and a network path between them. **Settings** lets you select an existing Reticulum configuration directory and choose or create a local identity. Leave the configuration field blank to use Reticulum’s default. New installations create the default identity at `~/.akita_courier_id.key`. Keep the key private and backed up to retain the same receive address.

### Upgrading an existing checkout

Use `akita_courier.py` in launchers and scripts. You can update an existing checkout to use the new repository URL with this command.

```bash
git remote set-url origin https://github.com/AkitaEngineering/Akita-Courier-for-Reticulum.git
```

Courier imports saved desktop paths on first launch. If you already have the earlier default key and no Courier key, it reuses that key in place. The receive address, transfer protocol and checkpoint format remain compatible with earlier installations. If you used a custom key, keep using that path in **Settings** or with `--identity`.

## Transfer a file

1. On the receiving device, select **Receive**, choose a folder and select **Start listening**. The default folder is `~/akita_received_files`.
2. Use the copy button beside **Your receive address**. Share that 32-character address with the sender. Keep the receiver open while it shows **Listening**.
3. On the sending device, select **Send**. Drop one file onto the window or choose **Browse files**, paste the address and select **Send file**.
4. Watch the progress, byte counts and transfer speed. Select an entry in **Transfer activity** to see the file path, read an error or open the containing folder. **Clear** removes the history from this window and leaves your files alone.

| Sending a file | Listening for files |
| --- | --- |
| [![A transfer in progress with speed, percentage and previously sent files](docs/transfer.png)](docs/transfer.png) | [![The receiver listening after three successful transfers](docs/receive.png)](docs/receive.png) |

The screenshots show a local loopback transfer. Speed on other links depends on the network.

The receiver accepts new filenames automatically while listening. Use a dedicated receive folder and stop listening when done. The app handles one transfer at a time and returns to listening after each incoming transfer. It remembers the receive folder and saved settings. Transfer history is kept in memory for the current session.

Press **Ctrl+O** to choose a file, **Ctrl+Enter** to activate the main action or **F1** for help.

## Command line

Start the receiver first.

```bash
python akita_courier.py receive --recvdir ./inbox --conflict-policy skip -v
```

Copy the **Service Announce Hash** from its output. Replace the example address below with that hash.

```bash
python akita_courier.py send -d 9f8e7d6c5b4a32109f8e7d6c5b4a3210 -f ./archive.zip -v
```

The sender also accepts the receiver’s Reticulum identity hash. If copying the angle-bracketed format printed by some Reticulum tools, quote it in the shell. A successful transfer and a deliberate skip both exit with status 0 and print different results. Connection and transfer failures exit with a nonzero status. Use **Ctrl+C** to stop a listener.

| Option | Purpose |
| --- | --- |
| `-i PATH`, `--identity PATH` | Load an identity or create one at a new path. |
| `--config DIR` | Select a Reticulum configuration directory. |
| `-f PATH`, `--file PATH` | Choose the source file. Required for `send`. |
| `-d HASH`, `--destination HASH` | Set the remote address. Required for `send`. |
| `--recvdir PATH` | Set the folder for incoming files. |
| `--conflict-policy` | Choose how to handle existing files that cannot resume. |
| `-v`, `-vv`, `-vvv` | Increase diagnostic logging. |

Use `python akita_courier.py --help` to see all options.

## Resume and replacement

To resume, send the same unchanged file to the same receiver folder. Keep the partial file and its `.checkpoint` file together. Courier checks the filename, size, modification time, permissions and saved byte offset. It asks the sender for the next byte with `ZRPOS` when these match. Resume uses metadata and the partial file length, so avoid editing either copy during a transfer.

If an existing file cannot resume, the receiver follows the selected conflict policy.

| Desktop choice | CLI value | Behavior |
| --- | --- | --- |
| Ask before replacing | `prompt` | The default. The desktop skips after 25 seconds without an answer. A noninteractive CLI skips automatically. |
| Skip existing files | `skip` | Keep the existing file and report the skip to the sender. |
| Replace existing files | `overwrite` | Write the replacement to a separate `.akita-part` file. Replace the original only after the new file is complete. |

Courier removes the checkpoint after a successful transfer. Replacements need space for the incoming file alongside the existing copy. The suffixes `.checkpoint` and `.akita-part` are reserved for transfer state.

## Limits and troubleshooting

- Each file must be smaller than 4 GiB because the protocol uses 32-bit byte offsets. The encoded filename and metadata must fit in a single link packet.
- If Courier cannot find the receiver, check the copied address, verify that the other device is listening and confirm both devices use the intended Reticulum configuration. Add `-vv` for diagnostic output.
- Courier uses a ZMODEM-inspired protocol between Reticulum peers. It uses CRC16 on headers and file information, negotiates CRC32 for data chunks and acknowledges written offsets. The sender waits for confirmation after the end-of-file frame. The receiver applies the modification time and ordinary permission bits where supported.

## Tests

Use Python 3.10 or later to install the development requirements and run the tests.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The suite includes offscreen Qt tests and transfers between separate Reticulum processes over a private TCP loopback interface. These tests use temporary configuration directories and identities.

## License

Akita Courier for Reticulum is licensed under the [GNU General Public License v3.0 or later](LICENSE) (`GPL-3.0-or-later`). See [NOTICE](NOTICE) for copyright and licensing details. The desktop app also includes the full license under **Help → About Akita Courier**.
