"""
server.py - Control Room (TCP server) for the Campus Emergency Coordination System.

Run:  python server.py   then click "Start Server".

THREADS
  - GUI thread (main)   : runs Tkinter. The ONLY thread allowed to touch widgets.
  - Accept thread       : waits for new TCP connections.
  - One thread / client : reads that client's messages.

Network threads never touch the GUI directly (Tkinter is not thread-safe).
They put events on a queue, and the GUI thread checks that queue every 100 ms.

SHARED DATA AND LOCKS
  - clients_lock : protects the list of connected clients
  - alerts_lock  : protects the alerts dictionary and the next alert ID
  - file_lock    : protects writes to alerts_log.txt
  - each client has its own send_lock, because the GUI thread (status buttons,
    broadcasts) and that client's handler thread can both send on the socket.
"""

import json
import os
import queue
import socket
import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk

import protocol as P

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alerts_log.txt")


class ClientConnection:
    """One connected reporting station."""

    def __init__(self, sock, addr):
        self.sock = sock
        self.addr = addr
        self.station = None                 # set when the HELLO message arrives
        self.send_lock = threading.Lock()

    def send(self, msg):
        with self.send_lock:
            P.send_msg(self.sock, msg)

    def label(self):
        return self.station or f"{self.addr[0]}:{self.addr[1]}"


class ControlRoomServer:
    def __init__(self, root):
        self.root = root
        self.root.title("Campus Emergency Control Room (Server)")
        self.root.geometry("1050x720")

        self.server_sock = None
        self.running = False

        self.clients = []
        self.clients_lock = threading.Lock()

        self.alerts = {}                    # alert_id -> alert dict
        self.next_alert_id = 1
        self.alerts_lock = threading.Lock()

        self.file_lock = threading.Lock()
        self.events = queue.Queue()         # network threads -> GUI thread

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.process_events)

    # ================================================================== UI
    def _build_ui(self):
        ttk.Style().theme_use("clam")       # "clam" shows row colours on every OS

        # ---- top bar: IP, port, start/stop, station count
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Server IP:").pack(side="left")
        ttk.Label(top, text=P.get_local_ip(), font=("Segoe UI", 11, "bold")).pack(side="left", padx=(3, 15))
        ttk.Label(top, text="Port:").pack(side="left")
        self.port_var = tk.StringVar(value=str(P.DEFAULT_PORT))
        self.port_entry = ttk.Entry(top, textvariable=self.port_var, width=7)
        self.port_entry.pack(side="left", padx=(3, 15))
        self.start_btn = ttk.Button(top, text="Start Server", command=self.toggle_server)
        self.start_btn.pack(side="left")
        self.state_lbl = ttk.Label(top, text="  STOPPED", foreground="red", font=("Segoe UI", 10, "bold"))
        self.state_lbl.pack(side="left", padx=10)
        self.count_lbl = ttk.Label(top, text="Connected stations: 0", font=("Segoe UI", 10, "bold"))
        self.count_lbl.pack(side="right")

        # ---- live alert table
        table_frame = ttk.LabelFrame(self.root, text="Live Alerts", padding=5)
        table_frame.pack(fill="both", expand=True, padx=8)
        cols = ("id", "time", "station", "type", "location", "priority", "status")
        headings = ("ID", "Time", "Station", "Type", "Location", "Priority", "Status")
        widths = (50, 80, 170, 90, 180, 80, 110)
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=12)
        for col, head, width in zip(cols, headings, widths):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=width, anchor="center")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("critical", background="#ffcccc", foreground="#b00000")
        self.tree.tag_configure("resolved", foreground="gray")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        # ---- description + status buttons
        actions = ttk.Frame(self.root, padding=8)
        actions.pack(fill="x")
        self.desc_lbl = ttk.Label(actions, text="Select an alert to see its description.",
                                  wraplength=650, justify="left")
        self.desc_lbl.pack(side="left", fill="x", expand=True)
        buttons = ttk.Frame(actions)
        buttons.pack(side="right")
        ttk.Button(buttons, text="Acknowledge", command=lambda: self.update_status("Acknowledged")).pack(side="left", padx=3)
        ttk.Button(buttons, text="Dispatch", command=lambda: self.update_status("Dispatched")).pack(side="left", padx=3)
        ttk.Button(buttons, text="Resolve", command=lambda: self.update_status("Resolved")).pack(side="left", padx=3)

        # ---- broadcast box
        bc = ttk.LabelFrame(self.root, text="Broadcast to all stations", padding=5)
        bc.pack(fill="x", padx=8)
        self.bc_var = tk.StringVar()
        bc_entry = ttk.Entry(bc, textvariable=self.bc_var)
        bc_entry.pack(side="left", fill="x", expand=True, padx=(0, 5))
        bc_entry.bind("<Return>", lambda e: self.broadcast())
        ttk.Button(bc, text="Send Broadcast", command=self.broadcast).pack(side="right")

        # ---- activity log
        log_frame = ttk.LabelFrame(self.root, text="Activity Log", padding=5)
        log_frame.pack(fill="both", padx=8, pady=8)
        self.log_box = scrolledtext.ScrolledText(log_frame, height=8, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True)

    def log(self, text):
        """Add a line to the activity log. GUI thread only."""
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{stamp}] {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    # ================================================================== start / stop
    def toggle_server(self):
        if self.running:
            self.stop_server()
        else:
            self.start_server()

    def start_server(self):
        try:
            port = int(self.port_var.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid port", "Port must be a number between 1 and 65535.")
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)    # SOCK_STREAM = TCP
        if os.name != "nt":
            # lets us restart immediately on Linux/Mac instead of waiting for TIME_WAIT
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))    # 0.0.0.0 = accept connections on every network interface
            sock.listen(10)
        except OSError as e:
            sock.close()
            messagebox.showerror("Error", f"Could not start server on port {port}:\n{e}")
            return
        # accept() wakes up every 0.5 s so the thread can notice when we stop the server
        sock.settimeout(0.5)

        self.server_sock = sock
        self.running = True
        threading.Thread(target=self.accept_loop, daemon=True).start()

        self.start_btn.configure(text="Stop Server")
        self.port_entry.configure(state="disabled")
        self.state_lbl.configure(text="  RUNNING", foreground="green")
        self.log(f"Server listening on 0.0.0.0:{port} (TCP)")

    def stop_server(self):
        self.running = False
        try:
            self.server_sock.close()
        except OSError:
            pass
        with self.clients_lock:
            clients = list(self.clients)
        for client in clients:
            try:
                client.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.sock.close()

        self.start_btn.configure(text="Start Server")
        self.port_entry.configure(state="normal")
        self.state_lbl.configure(text="  STOPPED", foreground="red")
        self.log("Server stopped.")

    # ================================================================== network threads
    def accept_loop(self):
        while self.running:
            try:
                conn, addr = self.server_sock.accept()     # TCP 3-way handshake completes here
            except socket.timeout:
                continue
            except OSError:
                break                                      # listening socket was closed
            client = ClientConnection(conn, addr)
            with self.clients_lock:
                self.clients.append(client)
            self.events.put(("log", f"New TCP connection from {addr[0]}:{addr[1]}"))
            threading.Thread(target=self.handle_client, args=(client,), daemon=True).start()

    def handle_client(self, client):
        """Runs in its own thread: read messages from one client until it disconnects."""
        try:
            while self.running:
                msg = P.recv_msg(client.sock)
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == P.HELLO:
                    self.handle_hello(client, msg)
                elif mtype == P.ALERT:
                    self.handle_alert(client, msg)
                else:
                    self.events.put(("log", f"Unknown message type from {client.label()}: {mtype}"))
        except (OSError, ValueError):
            pass                                           # disconnected or sent garbage
        finally:
            self.remove_client(client)

    def handle_hello(self, client, msg):
        station = str(msg.get("station", "")).strip() or client.label()
        client.station = station
        client.send({"type": P.WELCOME, "message": f"Connected to control room as '{station}'"})

        # if this station reconnects, send back the alerts it reported earlier
        with self.alerts_lock:
            past = [dict(a) for a in self.alerts.values() if a["station"] == station]
        if past:
            client.send({"type": P.ALERT_LIST, "alerts": past})

        self.events.put(("log", f"Station registered: '{station}' from {client.addr[0]}"))
        self.events.put(("count", None))

    def handle_alert(self, client, msg):
        priority = msg.get("priority") if msg.get("priority") in P.PRIORITIES else "Medium"
        now = datetime.now()
        with self.alerts_lock:
            alert_id = self.next_alert_id
            self.next_alert_id += 1
            alert = {
                "id": alert_id,
                "time": now.strftime("%H:%M:%S"),
                "station": client.label(),
                "emergency": str(msg.get("emergency", "Other")),
                "location": str(msg.get("location", "")),
                "priority": priority,
                "desc": str(msg.get("desc", "")),
                "status": "Received",
            }
            self.alerts[alert_id] = alert
            snapshot = dict(alert)

        self.write_log("NEW_ALERT", snapshot)
        # application-level confirmation: tells the client which ID its alert got
        client.send({"type": P.ALERT_RECEIVED, "client_ref": msg.get("client_ref"),
                     "alert_id": alert_id, "status": "Received"})
        self.events.put(("new_alert", snapshot))
        self.events.put(("log", f"ALERT #{alert_id} [{priority}] {snapshot['emergency']} at "
                                f"{snapshot['location']} from '{snapshot['station']}'"))

    def remove_client(self, client):
        with self.clients_lock:
            if client in self.clients:
                self.clients.remove(client)
        try:
            client.sock.close()
        except OSError:
            pass
        self.events.put(("log", f"Disconnected: {client.label()}"))
        self.events.put(("count", None))

    # ================================================================== sending (GUI thread)
    def send_to_station(self, station, msg):
        """Send to every connection registered under this station name. Returns how many got it."""
        with self.clients_lock:
            targets = [c for c in self.clients if c.station == station]
        sent = 0
        for c in targets:
            try:
                c.send(msg)
                sent += 1
            except OSError:
                pass                     # its handler thread will notice and remove it
        return sent

    def broadcast(self):
        text = self.bc_var.get().strip()
        if not text:
            return
        if not self.running:
            messagebox.showwarning("Server stopped", "Start the server first.")
            return
        with self.clients_lock:
            targets = [c for c in self.clients if c.station]
        sent = 0
        for c in targets:
            try:
                c.send({"type": P.BROADCAST, "message": text})
                sent += 1
            except OSError:
                pass
        self.bc_var.set("")
        self.write_log("BROADCAST", {"message": text, "stations_reached": sent})
        self.log(f"BROADCAST to {sent} station(s): {text}")

    def update_status(self, new_status):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("No alert selected", "Select an alert in the table first.")
            return
        alert_id = int(selected[0])

        with self.alerts_lock:
            alert = self.alerts.get(alert_id)
            if alert is None:
                return
            current = alert["status"]
            allowed = P.STATUSES.index(new_status) > P.STATUSES.index(current)
            if allowed:
                alert["status"] = new_status
                snapshot = dict(alert)

        if not allowed:
            messagebox.showwarning("Not allowed", f"Alert #{alert_id} is already '{current}'.\n"
                                                  "Status can only move forward.")
            return

        self.refresh_row(snapshot)
        self.on_select()
        self.write_log("STATUS_UPDATE", {"id": alert_id, "status": new_status})
        sent = self.send_to_station(snapshot["station"],
                                    {"type": P.STATUS_UPDATE, "alert_id": alert_id, "status": new_status})
        note = "" if sent else " (station offline, it will get it on reconnect)"
        self.log(f"Alert #{alert_id} -> {new_status}{note}")

    # ================================================================== table helpers
    @staticmethod
    def row_values(a):
        return (a["id"], a["time"], a["station"], a["emergency"], a["location"], a["priority"], a["status"])

    @staticmethod
    def row_tags(a):
        if a["status"] == "Resolved":
            return ("resolved",)
        if a["priority"] == "Critical":
            return ("critical",)
        return ()

    def add_alert_row(self, alert):
        self.tree.insert("", 0, iid=str(alert["id"]), values=self.row_values(alert), tags=self.row_tags(alert))
        if alert["priority"] == "Critical":
            self.root.bell()

    def refresh_row(self, alert):
        iid = str(alert["id"])
        if self.tree.exists(iid):
            self.tree.item(iid, values=self.row_values(alert), tags=self.row_tags(alert))

    def on_select(self, event=None):
        selected = self.tree.selection()
        if not selected:
            return
        with self.alerts_lock:
            a = self.alerts.get(int(selected[0]))
            a = dict(a) if a else None
        if a:
            self.desc_lbl.configure(text=f"#{a['id']} {a['emergency']} at {a['location']} "
                                         f"[{a['status']}]: {a['desc'] or '(no description)'}")

    def update_count(self):
        with self.clients_lock:
            n = sum(1 for c in self.clients if c.station)
        self.count_lbl.configure(text=f"Connected stations: {n}")

    # ================================================================== file log
    def write_log(self, event, data):
        """Append one JSON line per event to alerts_log.txt."""
        record = {"logged_at": datetime.now().isoformat(timespec="seconds"), "event": event, **data}
        try:
            with self.file_lock:
                with open(LOG_FILE, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record) + "\n")
        except OSError as e:
            self.events.put(("log", f"Could not write log file: {e}"))

    # ================================================================== event pump
    def process_events(self):
        """Runs on the GUI thread every 100 ms and applies events from network threads."""
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "log":
                    self.log(data)
                elif kind == "new_alert":
                    self.add_alert_row(data)
                elif kind == "count":
                    self.update_count()
        except queue.Empty:
            pass
        self.root.after(100, self.process_events)

    def on_close(self):
        if self.running:
            self.stop_server()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    ControlRoomServer(root)
    root.mainloop()