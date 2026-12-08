"""
client.py - Reporting Station (TCP client) for the Campus Emergency Coordination System.

Run:  python client.py   then enter the server's IP, port and a station name.

THREADS
  - GUI thread (main) : runs Tkinter and does all SENDING.
  - Receive thread    : blocks on recv_msg() and puts every message on a queue.

The GUI thread checks that queue every 100 ms with root.after(), so the window
never freezes and widgets are only touched from the GUI thread (Tkinter is not
thread-safe). Only one thread sends and only one receives, so no lock is needed.
"""

import queue
import socket
import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk

import protocol as P


class ReportingStation:
    def __init__(self, root):
        self.root = root
        self.root.title("Campus Emergency Reporting Station (Client)")
        self.root.geometry("860x660")

        self.sock = None
        self.connected = False
        self.station = ""
        self.events = queue.Queue()      # receive thread -> GUI thread
        self.ref_counter = 0             # local reference for each alert we send
        self.alert_rows = {}             # server alert_id -> table row id

        ttk.Style().theme_use("clam")
        self.connect_frame = self._build_connect_frame()
        self.main_frame = self._build_main_frame()
        self.show_connect()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.process_events)

    # ================================================================== connect screen
    def _build_connect_frame(self):
        frame = ttk.Frame(self.root, padding=40)
        ttk.Label(frame, text="Campus Emergency Reporting Station",
                  font=("Segoe UI", 16, "bold")).grid(row=0, column=0, columnspan=2, pady=(0, 25))

        self.ip_var = tk.StringVar(value="127.0.0.1")
        self.port_var = tk.StringVar(value=str(P.DEFAULT_PORT))
        self.station_var = tk.StringVar(value="Block A Reception")
        fields = (("Server IP:", self.ip_var), ("Port:", self.port_var), ("Station name:", self.station_var))
        for i, (label, var) in enumerate(fields, start=1):
            ttk.Label(frame, text=label).grid(row=i, column=0, sticky="e", padx=5, pady=6)
            entry = ttk.Entry(frame, textvariable=var, width=30)
            entry.grid(row=i, column=1, sticky="w", pady=6)
            entry.bind("<Return>", lambda e: self.connect())

        ttk.Button(frame, text="Connect", command=self.connect).grid(row=4, column=0, columnspan=2, pady=20)
        self.conn_status = ttk.Label(frame, text="", foreground="red")
        self.conn_status.grid(row=5, column=0, columnspan=2)
        return frame

    # ================================================================== main screen
    def _build_main_frame(self):
        frame = ttk.Frame(self.root, padding=8)

        # ---- header
        header = ttk.Frame(frame)
        header.pack(fill="x")
        self.header_lbl = ttk.Label(header, text="", font=("Segoe UI", 11, "bold"))
        self.header_lbl.pack(side="left")
        ttk.Button(header, text="Disconnect", command=self.disconnect).pack(side="right")

        # ---- alert form
        form = ttk.LabelFrame(frame, text="Report an Emergency", padding=10)
        form.pack(fill="x", pady=8)

        ttk.Label(form, text="Emergency type:").grid(row=0, column=0, sticky="e", padx=5, pady=4)
        self.type_var = tk.StringVar(value=P.EMERGENCY_TYPES[0])
        ttk.Combobox(form, textvariable=self.type_var, values=P.EMERGENCY_TYPES,
                     state="readonly", width=15).grid(row=0, column=1, sticky="w", pady=4)

        ttk.Label(form, text="Priority:").grid(row=0, column=2, sticky="e", padx=(20, 5), pady=4)
        self.priority_var = tk.StringVar(value="Medium")
        ttk.Combobox(form, textvariable=self.priority_var, values=P.PRIORITIES,
                     state="readonly", width=12).grid(row=0, column=3, sticky="w", pady=4)

        ttk.Label(form, text="Location:").grid(row=1, column=0, sticky="e", padx=5, pady=4)
        self.location_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.location_var, width=50).grid(row=1, column=1, columnspan=3,
                                                                        sticky="w", pady=4)

        ttk.Label(form, text="Description:").grid(row=2, column=0, sticky="ne", padx=5, pady=4)
        self.desc_text = tk.Text(form, width=60, height=3, font=("Segoe UI", 9))
        self.desc_text.grid(row=2, column=1, columnspan=3, sticky="w", pady=4)

        tk.Button(form, text="SEND ALERT", command=self.send_alert, bg="#c62828", fg="white",
                  activebackground="#8e0000", activeforeground="white",
                  font=("Segoe UI", 11, "bold"), padx=20, pady=6).grid(row=0, column=4, rowspan=3, padx=20)

        # ---- my alerts table
        table_frame = ttk.LabelFrame(frame, text="My Alerts", padding=5)
        table_frame.pack(fill="both", expand=True)
        cols = ("id", "time", "type", "location", "priority", "status")
        headings = ("ID", "Time", "Type", "Location", "Priority", "Status")
        widths = (50, 80, 100, 250, 90, 120)
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=8)
        for col, head, width in zip(cols, headings, widths):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=width, anchor="center")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("critical", background="#ffcccc", foreground="#b00000")
        self.tree.tag_configure("resolved", foreground="gray")
        self.tree.tag_configure("pending", foreground="#888888")

        # ---- messages log
        log_frame = ttk.LabelFrame(frame, text="Messages", padding=5)
        log_frame.pack(fill="x", pady=(8, 0))
        self.log_box = scrolledtext.ScrolledText(log_frame, height=6, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True)
        return frame

    def show_connect(self, message="", color="red"):
        self.main_frame.pack_forget()
        self.connect_frame.pack(expand=True)
        self.conn_status.configure(text=message, foreground=color)

    def show_main(self):
        self.connect_frame.pack_forget()
        self.main_frame.pack(fill="both", expand=True)

    def log(self, text):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{stamp}] {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    # ================================================================== connection
    def connect(self):
        ip = self.ip_var.get().strip()
        station = self.station_var.get().strip()
        try:
            port = int(self.port_var.get())
        except ValueError:
            self.conn_status.configure(text="Port must be a number.", foreground="red")
            return
        if not ip or not station:
            self.conn_status.configure(text="Enter the server IP and a station name.", foreground="red")
            return

        self.conn_status.configure(text="Connecting...", foreground="black")
        self.root.update_idletasks()
        try:
            # TCP 3-way handshake happens inside create_connection()
            sock = socket.create_connection((ip, port), timeout=5)
            sock.settimeout(None)                          # back to blocking mode for the receive thread
            P.send_msg(sock, {"type": P.HELLO, "station": station})
        except OSError as e:
            self.conn_status.configure(text=f"Could not connect: {e}", foreground="red")
            return

        self.sock = sock
        self.connected = True
        self.station = station
        threading.Thread(target=self.receive_loop, args=(sock,), daemon=True).start()

        self.root.title(f"Reporting Station - {station}")
        self.header_lbl.configure(text=f"Station: {station}    |    Control room: {ip}:{port}")
        self.show_main()
        self.log(f"Connected to {ip}:{port}")

    def receive_loop(self, sock):
        """Runs in its own thread. Never touches widgets, only puts messages on the queue."""
        try:
            while True:
                self.events.put(("msg", P.recv_msg(sock)))
        except (OSError, ValueError):
            self.events.put(("disconnected", sock))

    def disconnect(self):
        self.connected = False
        self.close_socket()
        self.show_connect("Disconnected.", "black")

    def close_socket(self):
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()

    # ================================================================== sending
    def send_alert(self):
        if not self.connected:
            return
        location = self.location_var.get().strip()
        if not location:
            messagebox.showwarning("Missing location", "Please enter the location of the emergency.")
            return

        self.ref_counter += 1
        ref = f"r{self.ref_counter}"
        msg = {
            "type": P.ALERT,
            "client_ref": ref,                             # lets us match the server's reply to this row
            "emergency": self.type_var.get(),
            "location": location,
            "priority": self.priority_var.get(),
            "desc": self.desc_text.get("1.0", "end").strip(),
        }
        try:
            P.send_msg(self.sock, msg)
        except OSError as e:
            messagebox.showerror("Send failed", f"Could not send alert:\n{e}")
            return

        self.tree.insert("", 0, iid=ref, tags=("pending",),
                         values=("-", datetime.now().strftime("%H:%M:%S"), msg["emergency"],
                                 location, msg["priority"], "Sending..."))
        self.location_var.set("")
        self.desc_text.delete("1.0", "end")
        self.log(f"Sent {msg['priority']} {msg['emergency']} alert for {location}")

    # ================================================================== receiving (GUI thread)
    def process_events(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "msg":
                    self.handle_message(data)
                elif kind == "disconnected":
                    self.handle_disconnect(data)
        except queue.Empty:
            pass
        self.root.after(100, self.process_events)

    def handle_message(self, msg):
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")

        if mtype == P.WELCOME:
            self.log(msg.get("message", "Registered with control room."))

        elif mtype == P.ALERT_RECEIVED:
            ref, alert_id = msg.get("client_ref"), msg.get("alert_id")
            if ref and self.tree.exists(ref):
                self.alert_rows[alert_id] = ref
                self.tree.set(ref, "id", alert_id)
                self.set_status(ref, msg.get("status", "Received"))
                self.log(f"Control room received your alert. ID #{alert_id}")

        elif mtype == P.STATUS_UPDATE:
            alert_id, status = msg.get("alert_id"), msg.get("status")
            iid = self.alert_rows.get(alert_id)
            if iid and self.tree.exists(iid):
                self.set_status(iid, status)
                self.log(f"Alert #{alert_id} is now {status.upper()}")

        elif mtype == P.ALERT_LIST:
            # after a reconnect: sync statuses, and add alerts we don't have (e.g. app was restarted)
            for a in msg.get("alerts", []):
                iid = self.alert_rows.get(a["id"])
                if iid and self.tree.exists(iid):
                    self.set_status(iid, a["status"])
                else:
                    iid = f"s{a['id']}"
                    self.alert_rows[a["id"]] = iid
                    self.tree.insert("", "end", iid=iid, values=(a["id"], a["time"], a["emergency"],
                                                                 a["location"], a["priority"], a["status"]))
                    self.set_status(iid, a["status"])
            self.log(f"Synced {len(msg.get('alerts', []))} earlier alert(s) from the control room")

        elif mtype == P.BROADCAST:
            text = msg.get("message", "")
            self.log(f"BROADCAST: {text}")
            self.root.bell()
            messagebox.showwarning("CONTROL ROOM BROADCAST", text, parent=self.root)

    def set_status(self, iid, status):
        self.tree.set(iid, "status", status)
        priority = self.tree.set(iid, "priority")
        if status == "Resolved":
            tags = ("resolved",)
        elif priority == "Critical":
            tags = ("critical",)
        else:
            tags = ()
        self.tree.item(iid, tags=tags)

    def handle_disconnect(self, sock):
        # ignore the old receive thread's notice after the user pressed Disconnect / reconnected
        if sock is not self.sock or not self.connected:
            return
        self.connected = False
        self.close_socket()
        self.show_connect("Lost connection to the control room. Reconnect when it is back.")
        messagebox.showerror("Disconnected", "Connection to the control room was lost.")

    def on_close(self):
        if self.connected:
            self.connected = False
            self.close_socket()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    ReportingStation(root)
    root.mainloop()