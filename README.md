# Campus Emergency Coordination System

A TCP client-server application built for the Socket Programming semester project. Staff or students report emergencies (fire, medical, security, accident) from a **reporting station**. A **control room** receives each alert, updates its status, and tracks it until it is resolved.

**Protocol:** TCP | **Language:** Python 3 (socket, threading, json, Tkinter), with no external libraries

## Files

| File | Purpose |
|---|---|
| `protocol.py` | Shared message format: JSON messages with a 4-byte length prefix |
| `server.py` | Control Room GUI: accepts multiple stations, live alert table, status updates, broadcasts |
| `client.py` | Reporting Station GUI: connects to the server, sends alerts, shows live status and broadcasts |
| `alerts_log.txt` | Created by the server at runtime, with one JSON line per event |

## How to run

1. Install Python 3 and tick **"Add python.exe to PATH"** in the installer. Tkinter is included.
2. **Server PC:** run `python server.py`, then click **Start Server**. The PC's IP is shown in the top bar. Allow Python through Windows Firewall when it asks.
3. **Client PC(s):** run `python client.py`, then enter the server's IP, port `5000` and a station name, and click **Connect**.
4. All PCs must be on the same Wi-Fi or hotspot. To test on one PC, run the server and several clients in separate terminals and connect them to `127.0.0.1`.

## Message protocol

Every message is JSON, preceded by its length as a 4-byte big-endian integer. TCP is a byte stream with no message boundaries, so the receiver needs the length to know where each message ends.

| Type | Direction | Purpose |
|---|---|---|
| `HELLO` | client → server | Register the station name |
| `WELCOME` | server → client | Confirm registration |
| `ALERT` | client → server | New emergency report, with a `client_ref` |
| `ALERT_RECEIVED` | server → client | Confirm the alert was stored and give its server ID |
| `STATUS_UPDATE` | server → client | Status changed: Received → Acknowledged → Dispatched → Resolved |
| `BROADCAST` | server → all clients | Message from the control room |
| `ALERT_LIST` | server → client | The station's earlier alerts, sent when it reconnects |

## Why TCP

An emergency alert must not be lost, duplicated or delivered out of order. TCP provides reliable, ordered delivery through the three-way handshake, acknowledgements and retransmission. With UDP, an alert could be dropped without anyone knowing. On top of TCP, the server also sends its own confirmation (`ALERT_RECEIVED`), so the client knows the alert was actually processed.

## Design notes

- **Threading:** the server runs one accept thread and one thread per client. The client runs a separate receive thread. Network threads never touch the GUI: they put events on a queue, and the GUI thread reads it every 100 ms, because Tkinter is not thread-safe.
- **Concurrency:** locks protect the shared client list, the alert data, the log file, and each client's socket while sending.
- **Binding:** the server binds to `0.0.0.0` so that other PCs on the network can connect.

## Limitations

- Works on a LAN only, not over the internet
- No encryption (TLS could be added)
- Alerts are kept in memory and in a text log, not in a database