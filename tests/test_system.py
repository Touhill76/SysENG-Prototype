# tests/test_system.py

import sys
import os
import signal
import socket
import json
from time import sleep
from subprocess import Popen, PIPE
from tempfile import NamedTemporaryFile
from typing import Final
from reconnect import ReConnect
import address_book


def spawn_subprocess(script: str,
                     args: list[str] = [],
                     readiness_indicator: str = "") -> Popen:
    """
    Spawn a subprocess that runs a Python script. Optionally wait for a
    readiness indicator to be printed to stdout.

    Parameters
    ----------
    script: str
        A string naming the Python script to run. Note that as per the
        configurations in pyproject.toml, pytest runs from the project root
        directory, so all paths are relative to project root.

    args: list[str]
        An optional parameter consisting of a list of strings to pass to the
        Python script as arguments.

    readiness_indicator: str
        An optional parameter allowing the user to pass a string matching the
        readiness indicator that the Python script will print to stdout. If
        empty, no readiness check will be performed.

    Returns
    -------
    Popen
        Returns a subprocess.Popen object poiting to the running Python script.

    Raises
    ------
    FileNotFoundError
        if parameter 'scipt' points to a file that does not exist.
    """

    command = [sys.executable, script] + args

    # Spawn subprocess
    proc = Popen(command,
                 stdout=PIPE,
                 text=True)

    # If user passed a readiness indicator
    if readiness_indicator:
        assert proc.stdout is not None

        # Block until readiness indicator is received
        while True:
            sleep(0.01)
            if proc.stdout.readline().strip() == readiness_indicator:
                break

    return proc


def create_message(destination_port: int, message: str) -> bytes:
    """
    Convert a string to a sendable message.

    Parameters
    ----------
    destination: int
        Port that message should be sent to.

    message: str
        String to send as message.

    Returns
    -------
    bytes
        Returns message ready to send using TCP socket.
    """
    message_json = {
        "destination": destination_port,
        "message": message
    }
    rc = ReConnect(0)
    return rc._serialize(message_json)


# ReConnect integration test
def test_system() -> None:

    n_connections: Final[int] = 10
    pids: list[int] = []
    temp_file: str = ""
    with NamedTemporaryFile(mode='w+t',
                            suffix='.json',
                            delete=False) as tf:
        temp_file = tf.name

    try:
        # Spawn communications system
        relay = spawn_subprocess("tests/dummy_server.py",
                                 [str(address_book.RELAY_PORT),
                                  str(n_connections)],
                                 "ready")
        pids.append(relay.pid)
        print("TCP server started")

        # Spawn ReConnect
        reconnect = spawn_subprocess("reconnect.py",
                                     [str(address_book.RELAY_PORT),
                                      "20",
                                      temp_file])
        pids.append(reconnect.pid)
        print("ReConnect started")

        # ReConnect will not enter relay mode until dummy_server.py closes.
        # Block execution until dummy_server.py's PID is no longer active.
        print("ReConnect monitoring port")
        while relay.poll() is None:
            sleep(0.1)

        print("TCP server stopped responding")
        print("ReConnect is taking over relay port")

        # Spawn Receivers
        rx_1 = spawn_subprocess("tests/dummy_server.py",
                                [str(address_book.RX_1),
                                 str(n_connections)],
                                "ready")
        print("Receiver 1 started")

        pids.append(rx_1.pid)
        rx_2 = spawn_subprocess("tests/dummy_server.py",
                                [str(address_book.RX_2),
                                 str(n_connections)],
                                "ready")
        pids.append(rx_2.pid)
        print("Receiver 2 started")

        # Send messages to receivers via ReConnect
        destinations = [address_book.RX_1, address_book.RX_2]
        for i in range(n_connections):
            for destination in destinations:
                message = create_message(destination, str(i))
                print(f"Sending message {str(message)} to receiver port "
                      f"{destination}")
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.connect(('localhost', address_book.RELAY_PORT))
                    s.sendall(message)
                    sleep(0.1)

        # Send handover request to ReConnect
        request = {"handover_key": address_book.RECONNECT_HANDOVER_KEY}
        print(f"Sending handover request message {request}")
        rc = ReConnect(address_book.RELAY_PORT)
        packet = rc._serialize(request)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.connect(('localhost', address_book.RELAY_PORT))
            client.sendall(packet)

        # Block until ReConnect lets go of the port
        print("Waiting for ReConnect to let go of relay port")
        rc.monitor(limit=10)
        print("ReConnect has let go of relay port")

        # Wait for ReConnect to finish writing counters file
        while reconnect.poll() is None:
            sleep(0.01)

        print("Reading counter file")
        # Read counters file and confirm expected entries
        with open(temp_file, 'r') as file:
            counters = json.load(file)

            expected_counters = {
                "tx_message_count": 2 * n_connections,
                "rx_message_count": 2 * n_connections,
                "rx_monitor_count": 0,
                "rx_handover_count": 1
            }

            print("--- Counters from file ---")
            print(f"{counters}")
            assert counters == expected_counters

    # Clean up temp file and kill any processes that are still running
    finally:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)

            # Ignore processes that have already closed
            except ProcessLookupError:
                pass

            # Ignore if test failed before file was created
            try:
                os.remove(temp_file)
            except FileNotFoundError:
                pass
