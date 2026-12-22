# akita_zmodem_rns.py
# GPLv3 Licensed
#
# Akita Zmodem for Reticulum: A file transfer utility using a Zmodem-like
# protocol over the Reticulum Network Stack.

import argparse
import json
import os
import queue
import shutil
import stat
import sys
import tempfile
import threading
import time

import RNS

from akita_zmodem_config import (
    DEFAULT_DIRECTORY,
    DEFAULT_IDENTITY,
    MAX_FILE_SIZE,
    SERVICE,
    check_source,
    load_identity,
    normalize_address,
    service_hash,
    validate_filename,
)
from akita_zmodem_helpers import (
    AKITA_APP_NAME,
    AKITA_CANFC32,
    AKITA_ZABORT,
    AKITA_ZACK,
    AKITA_ZBIN,
    AKITA_ZCAN,
    AKITA_ZCRCW,
    AKITA_ZDATA,
    AKITA_ZDLE,
    AKITA_ZEOF,
    AKITA_ZFERR,
    AKITA_ZFILE,
    AKITA_ZFIN,
    AKITA_ZNAK,
    AKITA_ZRINIT,
    AKITA_ZRPOS,
    AKITA_ZRQINIT,
    AKITA_ZSKIP,
    CRC32_LEN,
    ZMODEM_HEADER_LENGTH_BIN,
    ZMODEM_SUBPACKET_DATA_PREFIX_LEN,
    ZMODEM_SUBPACKET_DATA_SUFFIX_LEN,
    build_zmodem_header,
    crc16_func,
    crc32_func,
    parse_zmodem_header,
    zmodem_escape,
    zmodem_unescape,
)

# Global context variables
reticulum_instance = None
identity = None
target_link = None  # Active RNS Link for transfer
transfer_event = threading.Event()  # Signals completion/cancellation of a transfer attempt
receive_file_path = None  # Full path for the file being received
file_to_send_path = None  # Full path for the file being sent
is_sender_mode = False  # True if sender, False if receiver
current_file_size = 0
current_file_offset = 0  # Tracks file pointer offset for sending
receive_directory = DEFAULT_DIRECTORY
receive_conflict_policy = "prompt"
sender_last_acked_offset = 0
receiver_last_written_offset = 0
transfer_active = False
cancel_transfer_flag = threading.Event()
shutdown_requested = threading.Event()
session_use_crc32 = False

# Thread-safe queue for incoming packets on the active link
packet_queue = queue.Queue()


# The GUI runs one CLI worker at a time. Keep the event channel separate from
# human-readable diagnostics, including Reticulum's own logging.
event_stream = None
conflict_answers = queue.Queue()
session_lock = threading.RLock()
transfer_result = None
last_progress_at = 0.0


def notify(event, **fields):
    if event_stream:
        try:
            event_stream.write(json.dumps(dict(event=event, **fields)) + "\n")
            event_stream.flush()
        except BrokenPipeError:
            request_stop()


def report_progress(offset, total):
    global last_progress_at
    now = time.monotonic()
    if offset < total and now - last_progress_at < 0.1:
        return
    last_progress_at = now
    notify("progress", offset=offset, size=total)
    if not event_stream and sys.stdout.isatty():
        direction = "Sending" if is_sender_mode else "Receiving"
        percent = 100 * offset / total if total else 100
        print(f"\r{direction} {offset}/{total} bytes ({percent:.2f}%)  ", end="", flush=True)


def request_stop():
    shutdown_requested.set()
    cancel_transfer_flag.set()
    packet_queue.put(None)
    conflict_answers.put((None, "skip"))


def worker_commands():
    # An unbuffered pipe avoids holding the interpreter's stdin lock at exit.
    with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as commands:
        for line in commands:
            command = line.strip()
            if command == b"stop":
                break
            decision, _, request_id = command.partition(b" ")
            if decision in (b"overwrite", b"skip") and request_id.isdigit():
                conflict_answers.put((request_id.decode("ascii"), decision.decode("ascii")))
    request_stop()


# --- Link communication helpers ---
# RNS Links are asynchronous: data is sent via RNS.Packet and received via
# a packet callback. These helpers provide a synchronous-like interface used
# by the protocol threads.


def link_send(link, data):
    """Send data over an RNS Link by creating and sending a Packet."""
    if link and link.status == RNS.Link.ACTIVE:
        packet = RNS.Packet(link, data, create_receipt=False)
        result = packet.send()
        if result is False:
            RNS.log("link_send: Packet.send() returned False (link closed or no interface)", RNS.LOG_ERROR)
            return False
        return True
    return False


def link_receive(timeout=10):
    """Block until a packet arrives on the active link or timeout expires."""
    try:
        return packet_queue.get(timeout=timeout)
    except queue.Empty:
        return None


def link_packet_callback(message, packet):
    """Callback registered on the link to enqueue received packets."""
    with session_lock:
        if packet.link is target_link:
            packet_queue.put(message)


# --- Checkpointing Functions ---


def save_checkpoint(filename, offset, size, mtime=0, mode=0, staged=False):
    """Saves transfer checkpoint information."""
    base_fn = os.path.basename(filename)
    checkpoint_file = os.path.join(receive_directory, f"{base_fn}.checkpoint")
    checkpoint_data = {"filename": base_fn, "offset": offset, "size": size, "mtime": mtime, "mode": mode}
    if staged:
        checkpoint_data["staged"] = True
    # A stop during a write must never leave half a JSON document on disk.
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=receive_directory, delete=False) as tmp:
            temp_path = tmp.name
            json.dump(checkpoint_data, tmp)
        os.replace(temp_path, checkpoint_file)
    except OSError:
        if temp_path:
            os.unlink(temp_path)
        raise


def load_checkpoint(filename_basename):
    """Loads checkpoint information for a given basename."""
    checkpoint_file = os.path.join(receive_directory, f"{filename_basename}.checkpoint")
    try:
        if os.path.exists(checkpoint_file):
            with open(checkpoint_file, "r") as f:
                cp = json.load(f)
                if not isinstance(cp, dict):
                    return None
                cp.setdefault("mtime", 0)
                cp.setdefault("mode", 0)
                RNS.log(
                    f"Checkpoint loaded for {filename_basename}: Offset {cp['offset']}, Size {cp['size']}",
                    RNS.LOG_INFO,
                )
                return cp
    except (OSError, ValueError, KeyError) as e:
        RNS.log(f"Error loading checkpoint {checkpoint_file}: {e}", RNS.LOG_ERROR)
    return None


def delete_checkpoint(filename_basename):
    """Deletes checkpoint file for a given basename."""
    checkpoint_file = os.path.join(receive_directory, f"{filename_basename}.checkpoint")
    try:
        if os.path.exists(checkpoint_file):
            os.remove(checkpoint_file)
            RNS.log(f"Checkpoint deleted: {filename_basename}", RNS.LOG_INFO)
    except OSError as e:
        RNS.log(f"Error deleting checkpoint {checkpoint_file}: {e}", RNS.LOG_ERROR)


def sanitize_received_filename(filename):
    """Return a safe basename for a received file offer."""
    normalized = filename.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    validate_filename(basename)
    return basename


def resolve_receive_conflict(filename_basename):
    """Choose how to handle an existing file that cannot be resumed."""
    if receive_conflict_policy == "overwrite":
        RNS.log(f"Receiver: Overwriting existing file '{filename_basename}' by policy.", RNS.LOG_INFO)
        return "overwrite"

    if receive_conflict_policy == "skip":
        RNS.log(f"Receiver: Skipping existing file '{filename_basename}' by policy.", RNS.LOG_INFO)
        return "skip"

    if event_stream:
        # Bind the decision to this offer. A late answer to an expired prompt
        # must never authorize overwriting a subsequent file.
        request_id = str(time.monotonic_ns())
        deadline = time.monotonic() + 25
        notify("conflict", name=filename_basename, request_id=request_id)
        while not shutdown_requested.is_set() and target_link and target_link.status != RNS.Link.CLOSED:
            try:
                answer_id, decision = conflict_answers.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                break
            if answer_id == request_id:
                return decision
        return "skip"

    if not sys.stdin or not sys.stdin.isatty():
        RNS.log(
            f"Receiver: Existing file '{filename_basename}' cannot be resumed and stdin is not interactive. "
            "Use --conflict-policy overwrite or skip. Sending ZSKIP.",
            RNS.LOG_WARNING,
        )
        return "skip"

    print(f"File '{filename_basename}' already exists in '{receive_directory}'.")
    overwrite_choice = input("Overwrite? (y/N): ").strip().lower()
    if overwrite_choice == "y":
        RNS.log("Receiver: User chose to overwrite.", RNS.LOG_INFO)
        return "overwrite"

    RNS.log("Receiver: User chose not to overwrite. Sending ZSKIP.", RNS.LOG_INFO)
    return "skip"


def _link_repr(link):
    """Return a short string identifying a link for log messages."""
    if link and hasattr(link, "link_id") and link.link_id:
        return RNS.prettyhexrep(link.link_id)
    return "<unknown>"


# --- Reticulum Link Callbacks ---


def _start_link(link, sender):
    global target_link, transfer_active, session_use_crc32, transfer_result
    with session_lock:
        if transfer_active or shutdown_requested.is_set() or sender != is_sender_mode:
            RNS.log(f"Busy, rejecting link {_link_repr(link)}.", RNS.LOG_WARNING)
            link.teardown()
            return
        RNS.log(f"Link established {_link_repr(link)}", RNS.LOG_INFO)
        target_link = link
        transfer_active = True
        transfer_result = None
        session_use_crc32 = False
        cancel_transfer_flag.clear()
        transfer_event.clear()
        while not packet_queue.empty():
            packet_queue.get_nowait()
        link.set_packet_callback(link_packet_callback)
        if not sender:
            link.set_link_closed_callback(server_link_closed)
        protocol = run_zmodem_sender_protocol if sender else run_zmodem_receiver_protocol
        threading.Thread(target=protocol, name="ZAPS" if sender else "ZAPR", daemon=True).start()


def client_link_established(link):
    _start_link(link, True)


def server_link_established(link):
    _start_link(link, False)


def client_link_closed(link):
    with session_lock:
        if link is target_link:
            # Wake the protocol thread. Only that thread may finish the session,
            # after processing any queued response and closing its files.
            packet_queue.put(None)
        elif not transfer_active:
            transfer_event.set()  # Connection failed before establishment.


def server_link_closed(link):
    with session_lock:
        if link is target_link:
            packet_queue.put(None)
            conflict_answers.put((None, "skip"))


class TransferError(Exception):
    def __init__(self, message, frame=AKITA_ZABORT):
        super().__init__(message)
        self.frame = frame


def _run_protocol(protocol):
    global target_link, transfer_active, transfer_result, last_progress_at
    last_progress_at = 0
    message = ""
    try:
        transfer_result = protocol()
    except Exception as exc:  # noqa: BLE001 - report all worker failures to the waiting UI/CLI
        transfer_result = "failed"
        message = str(exc) or "The transfer was interrupted."
        RNS.log(message, RNS.LOG_ERROR)
        try:
            frame = exc.frame if isinstance(exc, TransferError) else AKITA_ZFERR
            if frame is not None:
                link_send(target_link, build_zmodem_header(frame))
        except Exception as error:  # noqa: BLE001 - preserve the initial failure during cleanup
            RNS.log(f"Could not send abort frame: {error}", RNS.LOG_WARNING)
    finally:
        try:
            if target_link and target_link.status != RNS.Link.CLOSED:
                target_link.teardown()
        except Exception as error:  # noqa: BLE001 - always release the session after teardown
            RNS.log(f"Could not close link: {error}", RNS.LOG_WARNING)
        with session_lock:
            target_link = None
            transfer_active = False
            notify("result", outcome=transfer_result, message=message)
            transfer_event.set()
    return transfer_result


def send_frame(frame_type, value=0, payload=b""):
    data = build_zmodem_header(frame_type, value) + payload
    if not link_send(target_link, data):
        raise TransferError("The link closed while sending a packet.", None)


def receive_frame(timeout=30):
    packet = link_receive(timeout=timeout)
    if not packet or cancel_transfer_flag.is_set():
        raise TransferError("No reply from the other device. Check the connection and try again.", AKITA_ZCAN)
    frame, value, length = parse_zmodem_header(packet)
    if frame == AKITA_ZFERR:
        raise TransferError("The other device could not read or save the file.", None)
    if frame in (AKITA_ZCAN, AKITA_ZABORT):
        raise TransferError("The other device cancelled the transfer.", None)
    return frame, value, packet[length:]


# --- Sender protocol ---


def run_zmodem_sender_protocol():
    return _run_protocol(_send_file)


def _send_file():
    global current_file_size, current_file_offset, sender_last_acked_offset, session_use_crc32

    filename = os.path.basename(file_to_send_path)
    info = check_source(file_to_send_path)
    current_file_size = info.st_size
    mode = stat.S_IMODE(info.st_mode)
    current_file_offset = sender_last_acked_offset = 0

    notify("status", message="Waiting for the receiver…")
    send_frame(AKITA_ZRQINIT)
    frame, flags, _ = receive_frame()
    if frame != AKITA_ZRINIT:
        raise TransferError("The receiver did not accept the handshake.", AKITA_ZCAN)
    session_use_crc32 = bool(flags & AKITA_CANFC32)

    metadata = f"{filename}\0{current_file_size} {oct(int(info.st_mtime))} {oct(mode)}\0".encode()
    offer = (
        AKITA_ZDLE
        + AKITA_ZBIN
        + zmodem_escape(metadata)
        + AKITA_ZDLE
        + AKITA_ZCRCW
        + crc16_func(metadata).to_bytes(2, "little")
    )
    mdu = getattr(target_link, "mdu", RNS.Link.MDU)
    if len(offer) + ZMODEM_HEADER_LENGTH_BIN > mdu:
        raise TransferError("The filename is too long for this link. Shorten it and try again.")
    send_frame(AKITA_ZFILE, payload=offer)
    frame, offset, _ = receive_frame()
    if frame == AKITA_ZSKIP:
        print(f"\nFile '{filename}' skipped by receiver.")
        return "skipped"
    if frame != AKITA_ZRPOS or offset > current_file_size:
        raise TransferError("The receiver requested an invalid starting position.")

    current_file_offset = sender_last_acked_offset = offset
    notify("start", name=filename, size=current_file_size, offset=offset)
    RNS.log(f"Sending '{filename}' from offset {offset}.", RNS.LOG_INFO)
    chunk_size = mdu - ZMODEM_HEADER_LENGTH_BIN - (CRC32_LEN if session_use_crc32 else 0)
    retries = 0
    with open(file_to_send_path, "rb") as source:
        while current_file_offset < current_file_size:
            if cancel_transfer_flag.is_set() or not target_link or target_link.status == RNS.Link.CLOSED:
                raise TransferError("The link closed before the file was sent.", AKITA_ZCAN)
            source.seek(current_file_offset)
            chunk = source.read(min(chunk_size, current_file_size - current_file_offset))
            if not chunk:
                raise TransferError("The source file changed during transfer.", AKITA_ZFERR)
            expected = current_file_offset + len(chunk)
            checksum = crc32_func(chunk).to_bytes(CRC32_LEN, "little") if session_use_crc32 else b""
            send_frame(AKITA_ZDATA, current_file_offset, chunk + checksum)

            next_offset = current_file_offset
            for _ in range(3):  # Ignore a bounded number of delayed or unrelated replies.
                packet = link_receive(timeout=15)
                if not packet or cancel_transfer_flag.is_set():
                    break
                frame, value, _ = parse_zmodem_header(packet)
                if frame == AKITA_ZACK and value == expected:
                    next_offset = value
                    break
                if frame == AKITA_ZRPOS:
                    if value > expected:
                        raise TransferError("The receiver requested an offset beyond the sent data.")
                    next_offset = value
                    break
                if frame == AKITA_ZNAK:
                    break
                if frame in (AKITA_ZCAN, AKITA_ZABORT, AKITA_ZFERR):
                    raise TransferError("The receiver stopped the transfer.", None)
            if next_offset <= current_file_offset:
                retries += 1
                RNS.log(f"Retrying from offset {next_offset} ({retries}/10).", RNS.LOG_WARNING)
                if retries >= 10:
                    raise TransferError("The receiver did not acknowledge the data after 10 attempts.")
            else:
                retries = 0
            current_file_offset = sender_last_acked_offset = next_offset
            report_progress(current_file_offset, current_file_size)

        final_info = os.fstat(source.fileno())
        if final_info.st_size != info.st_size or final_info.st_mtime_ns != info.st_mtime_ns:
            raise TransferError("The source file changed during transfer.", AKITA_ZFERR)

    notify("status", message="Confirming delivery…")
    send_frame(AKITA_ZEOF, current_file_size)
    for _ in range(3):
        frame, _, _ = receive_frame(timeout=15)
        if frame == AKITA_ZRINIT:
            break
        if frame != AKITA_ZACK:  # A delayed duplicate ACK can precede the EOF response.
            raise TransferError("The receiver did not confirm that it saved the file.")
    else:
        raise TransferError("The receiver did not confirm that it saved the file.")
    # ZRINIT after EOF confirms the file. ZFIN only closes the session.
    if link_send(target_link, build_zmodem_header(AKITA_ZFIN)):
        link_receive(timeout=5)
    print(f"\nFile '{filename}' sent successfully.")
    return "success"


# --- Receiver protocol ---


def run_zmodem_receiver_protocol():
    return _run_protocol(_receive_file)


def parse_offer(payload):
    """Validate the entire ZFILE subpacket before touching the destination."""
    if (
        len(payload) < ZMODEM_SUBPACKET_DATA_PREFIX_LEN + ZMODEM_SUBPACKET_DATA_SUFFIX_LEN
        or payload[:2] != AKITA_ZDLE + AKITA_ZBIN
        or payload[-4:-2] != AKITA_ZDLE + AKITA_ZCRCW
    ):
        raise TransferError("Malformed file offer.", AKITA_ZCAN)
    info = zmodem_unescape(payload[2:-4])
    if crc16_func(info) != int.from_bytes(payload[-2:], "little"):
        raise TransferError("File information failed its checksum.", AKITA_ZNAK)
    try:
        name, attrs = info.decode().rstrip("\0").split("\0")
        name = sanitize_received_filename(name)
        size, mtime, mode = attrs.split()
        size, mtime, mode = int(size), int(mtime, 8), int(mode, 8)
        if not 0 <= size <= MAX_FILE_SIZE or mtime < 0 or mode < 0:
            raise ValueError("Invalid file size, timestamp or permissions.")
    except ValueError as exc:
        raise TransferError(f"Invalid file information. {exc}", AKITA_ZFERR) from exc
    return name, size, mtime, mode & 0o777


def _check_regular_file(path):
    """Avoid following links or opening devices, including during resume."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise TransferError(f"Cannot write to a link or special file at {path}.", AKITA_ZFERR)
    return True


def _receive_file():
    global receive_file_path, current_file_size, receiver_last_written_offset, session_use_crc32

    frame, _, _ = receive_frame(timeout=30)
    if frame != AKITA_ZRQINIT:
        raise TransferError("Expected the sender handshake.", AKITA_ZCAN)
    session_use_crc32 = True
    send_frame(AKITA_ZRINIT, AKITA_CANFC32)
    frame, _, payload = receive_frame()
    if frame != AKITA_ZFILE:
        raise TransferError("Expected a file offer.", AKITA_ZCAN)
    name, current_file_size, mtime, mode = parse_offer(payload)
    receive_file_path = os.path.join(receive_directory, name)
    os.makedirs(receive_directory, exist_ok=True)
    RNS.log(f"Offered '{name}', {current_file_size} bytes.", RNS.LOG_INFO)
    notify("offer", name=name, size=current_file_size)

    exists = _check_regular_file(receive_file_path)
    checkpoint_path = receive_file_path + ".checkpoint"
    has_checkpoint = _check_regular_file(checkpoint_path)
    checkpoint = load_checkpoint(name) or {}
    partial_path = receive_file_path + ".akita-part"
    staged = checkpoint.get("staged") is True
    path = partial_path if staged else receive_file_path
    offset = checkpoint.get("offset")
    resume = (
        checkpoint.get("filename") == name
        and checkpoint.get("size") == current_file_size
        and checkpoint.get("mtime") == mtime
        and checkpoint.get("mode") == mode
        and type(offset) is int
        and 0 <= offset <= current_file_size
        and _check_regular_file(path)
        and os.path.getsize(path) == offset
    )
    if not resume:
        offset = 0
        if exists and resolve_receive_conflict(name) != "overwrite":
            send_frame(AKITA_ZSKIP)
            link_receive(timeout=2)  # Let the sender consume ZSKIP before closing.
            return "skipped"
        if has_checkpoint and checkpoint.get("filename") != name:
            raise TransferError(
                f"Move the unrelated or unreadable file at {checkpoint_path} and try again.", AKITA_ZFERR
            )
        # Keep the old destination intact until the replacement is complete.
        staged = exists
        path = partial_path if staged else receive_file_path
        if staged and _check_regular_file(path) and checkpoint.get("staged") is not True:
            raise TransferError(f"An unrelated file already exists at {path}.", AKITA_ZFERR)

    if shutdown_requested.is_set() or not target_link or target_link.status == RNS.Link.CLOSED:
        raise TransferError("The link closed before the file could be received.", None)
    if shutil.disk_usage(receive_directory).free < current_file_size - offset:
        raise TransferError("There is not enough free space in the receive folder.", AKITA_ZFERR)

    receiver_last_written_offset = offset
    notify("start", name=name, size=current_file_size, offset=offset)
    RNS.log(f"Receiving '{name}' from offset {offset}.", RNS.LOG_INFO)

    def checkpoint_progress():
        save_checkpoint(name, receiver_last_written_offset, current_file_size, mtime, mode, staged)

    if not resume and staged and os.path.exists(path):
        os.unlink(path)
    with open(path, "r+b" if resume else "xb") as output:
        if os.fstat(output.fileno()).st_size != offset:
            raise TransferError("The partial file changed while opening it.", AKITA_ZFERR)
        output.seek(offset)
        checkpoint_progress()
        send_frame(AKITA_ZRPOS, offset)
        _receive_data(output, checkpoint_progress)

    try:
        os.utime(path, (mtime, mtime))
        os.chmod(path, mode)
    except (OSError, OverflowError) as exc:
        RNS.log(f"Could not apply file attributes: {exc}", RNS.LOG_WARNING)
    if staged:
        os.replace(path, receive_file_path)
    delete_checkpoint(name)
    print(f"\nFile '{name}' received successfully to '{os.path.abspath(receive_file_path)}'.")

    # Confirm only after the data has been closed and moved into place.
    if link_send(target_link, build_zmodem_header(AKITA_ZRINIT)):
        packet = link_receive(timeout=10)
        if packet and parse_zmodem_header(packet)[0] == AKITA_ZFIN:
            link_send(target_link, build_zmodem_header(AKITA_ZFIN))
    return "success"


def _receive_data(output, checkpoint_progress):
    global receiver_last_written_offset

    resync_requests = 0
    while True:
        if cancel_transfer_flag.is_set() or not target_link or target_link.status == RNS.Link.CLOSED:
            raise TransferError("The transfer was interrupted. Send the same file again to resume.", None)
        packet = link_receive(timeout=20)
        if cancel_transfer_flag.is_set():
            raise TransferError("Transfer cancelled.", AKITA_ZCAN)
        frame, offset, header_length = parse_zmodem_header(packet)
        if frame in (AKITA_ZCAN, AKITA_ZABORT, AKITA_ZFERR):
            cancel_transfer_flag.set()
            raise TransferError("The sender stopped the transfer.", None)
        if frame == AKITA_ZEOF and offset == receiver_last_written_offset == current_file_size:
            return
        if frame == AKITA_ZDATA:
            payload = packet[header_length:]
            if session_use_crc32:
                data = payload[:-CRC32_LEN]
                if crc32_func(data) != int.from_bytes(payload[-CRC32_LEN:], "little"):
                    data = b""
            else:
                data = payload
            if data and offset == receiver_last_written_offset and offset + len(data) <= current_file_size:
                output.write(data)
                output.flush()
                receiver_last_written_offset += len(data)
                checkpoint_progress()
                report_progress(receiver_last_written_offset, current_file_size)
                resync_requests = 0
                send_frame(AKITA_ZACK, receiver_last_written_offset)
                continue
            if data and offset < receiver_last_written_offset:
                send_frame(AKITA_ZACK, receiver_last_written_offset)
                continue

        resync_requests += 1
        if resync_requests >= 10:
            cancel_transfer_flag.set()
            raise TransferError(
                "Could not resynchronize with the sender. Send the same file again to resume."
            )
        RNS.log(f"Requesting offset {receiver_last_written_offset} ({resync_requests}/10).", RNS.LOG_WARNING)
        send_frame(AKITA_ZRPOS, receiver_last_written_offset)


# --- Application and CLI ---


def run_receiver_listener_loop():
    global target_link, transfer_active
    try:
        while not shutdown_requested.is_set():
            with session_lock:
                if transfer_event.is_set():
                    if target_link and target_link.status != RNS.Link.CLOSED:
                        target_link.teardown()
                    target_link = None
                    transfer_active = False
                    cancel_transfer_flag.clear()
                    transfer_event.clear()
                    RNS.log("Receiver ready for new connection.", RNS.LOG_INFO)
            time.sleep(0.2)
    except KeyboardInterrupt:
        request_stop()
    if transfer_active:
        transfer_event.wait(timeout=2)


def find_destination(address, timeout=30):
    """Resolve either the service hash or the identity hash printed by the CLI."""
    raw = bytes.fromhex(normalize_address(address))
    candidates = (raw, service_hash(raw))
    requested = False
    deadline = time.monotonic() + timeout
    while not shutdown_requested.is_set():
        for candidate in candidates:
            if RNS.Transport.has_path(candidate):
                remote = RNS.Identity.recall(candidate)
                if remote and service_hash(remote) == candidate and raw in (candidate, remote.hash):
                    return RNS.Destination(
                        remote, RNS.Destination.OUT, RNS.Destination.SINGLE, AKITA_APP_NAME, SERVICE
                    )
        if not requested:
            for candidate in candidates:
                RNS.Transport.request_path(candidate)
            requested = True
        if time.monotonic() >= deadline:
            raise TimeoutError("No path to the receiver. Check the address and make sure they are listening.")
        shutdown_requested.wait(0.1)
    raise InterruptedError("Cancelled.")


def run_network(args):
    global reticulum_instance, identity, file_to_send_path, is_sender_mode
    global receive_directory, receive_conflict_policy

    is_sender_mode = args.mode == "send"
    if is_sender_mode:
        args.destination = normalize_address(args.destination)
        file_to_send_path = os.path.abspath(os.path.expanduser(args.file))
        check_source(file_to_send_path)
    else:
        receive_directory = os.path.abspath(os.path.expanduser(args.recvdir))
        receive_conflict_policy = args.conflict_policy
        os.makedirs(receive_directory, exist_ok=True)
        if not os.access(receive_directory, os.W_OK | os.X_OK):
            raise PermissionError(f"Cannot write to {receive_directory}.")

    identity = load_identity(args.identity)
    levels = [RNS.LOG_NOTICE, RNS.LOG_INFO, RNS.LOG_DEBUG, RNS.LOG_EXTREME]
    reticulum_instance = RNS.Reticulum(
        configdir=os.path.expanduser(args.config) if args.config else None,
        loglevel=levels[min(args.verbose, 3)],
    )
    RNS.log(f"Reticulum identity: {identity.hash.hex()}", RNS.LOG_INFO)

    if is_sender_mode:
        notify("status", message="Finding the receiver…")
        print(f"Finding a path to {args.destination}…", flush=True)
        destination = find_destination(args.destination)
        print(f"Connecting to {destination.hash.hex()}…", flush=True)
        notify("status", message="Connecting…")
        link = RNS.Link(
            destination, established_callback=client_link_established, closed_callback=client_link_closed
        )
        while not transfer_event.wait(0.1):
            if shutdown_requested.is_set():
                link.teardown()
                transfer_event.wait(timeout=2)
                break
        if not transfer_result and not shutdown_requested.is_set():
            raise ConnectionError("Could not connect. Make sure the receiver is listening and available.")
        return 0 if transfer_result in ("success", "skipped") else 1

    server = RNS.Destination(identity, RNS.Destination.IN, RNS.Destination.SINGLE, AKITA_APP_NAME, SERVICE)
    server.set_link_established_callback(server_link_established)
    server.announce()
    print("Receiver started and listening for connections.")
    print(f"  Reticulum identity hash: {identity.hash.hex()}")
    print(f"  Service Announce Hash: {server.hash.hex()}")
    print(f"  Receive folder: {receive_directory}")
    print("Press Ctrl+C to stop listening.", flush=True)
    notify("listening", address=server.hash.hex())
    run_receiver_listener_loop()
    return 0


def main():
    global event_stream
    parser = argparse.ArgumentParser(description="Akita Zmodem for Reticulum")
    parser.add_argument(
        "mode",
        nargs="?",
        default="gui",
        choices=["gui", "send", "receive"],
        help="Open the desktop app (default), send a file or listen for transfers.",
    )
    parser.add_argument(
        "-i",
        "--identity",
        metavar="PATH",
        default=DEFAULT_IDENTITY,
        help="Path to an existing or new Reticulum identity (default: %(default)s).",
    )
    parser.add_argument("--config", metavar="DIR", help="Reticulum configuration directory.")
    parser.add_argument("-d", "--destination", metavar="HASH", help="Receiver's service or identity hash.")
    parser.add_argument("-f", "--file", metavar="PATH", help="File to send.")
    parser.add_argument(
        "--recvdir",
        metavar="PATH",
        default=DEFAULT_DIRECTORY,
        help="Folder for incoming files (default: %(default)s).",
    )
    parser.add_argument(
        "--conflict-policy",
        choices=["prompt", "overwrite", "skip"],
        default="prompt",
        help="How to handle non-resumable files. Prompt skips without an interactive "
        "terminal in CLI mode (default: %(default)s).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Use -v for info, -vv for debug or -vvv for extreme logging.",
    )
    parser.add_argument("--gui-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.mode == "gui":
        try:
            from akita_zmodem_gui import run_gui
        except ImportError as error:
            parser.error(
                f"Desktop support needs PySide6. Install requirements.txt with Python 3.9+ ({error})."
            )
        return run_gui(args)
    if args.mode == "send" and not (args.destination and args.file):
        parser.error("Sender mode requires both --destination HASH and --file PATH.")
    if args.gui_worker:
        event_stream, sys.stdout = sys.stdout, sys.stderr
        threading.Thread(target=worker_commands, daemon=True).start()

    try:
        return run_network(args)
    except KeyboardInterrupt:
        request_stop()
        return 130
    except Exception as exc:  # noqa: BLE001 - convert startup failures to a nonzero exit and a GUI error
        notify("error", message=str(exc))
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if reticulum_instance is not None:
            RNS.Reticulum.exit_handler()


if __name__ == "__main__":
    sys.exit(main())
