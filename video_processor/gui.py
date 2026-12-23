import json
import os
import queue
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .core import input_path, output_path
from .desktop import open_directory
from .gui_support import (
    CleanJob, SettingsStore, execute_job, existing_folder,
    generated_filename, validate_filename,
)


MODES = ("Tags + encoder SEI", "Tags only")


class CleanerApp:
    def __init__(self, root: tk.Tk, store: SettingsStore | None = None, runner=execute_job):
        self.root = root
        self.store = store if store is not None else SettingsStore()
        self.runner = runner
        self.busy = False
        self.last_output = None
        self.worker = None
        self.results = queue.Queue()
        self.poll_id = None
        self._setting_filename = False
        self._automatic_filename = True
        self._last_remembered = self.store.load_folder()
        self.input_var = tk.StringVar(root)
        self.folder_var = tk.StringVar(root, str(self._last_remembered or ""))
        self.filename_var = tk.StringVar(root)
        self.mode_var = tk.StringVar(root, MODES[0])
        self.preview_var = tk.StringVar(root, "Choose a video to get started.")
        self.status_var = tk.StringVar(root, "Ready. Original files stay untouched.")
        self.warning_var = tk.StringVar(root)
        self._build()
        self.input_var.trace_add("write", self._input_changed)
        self.folder_var.trace_add("write", self._folder_changed)
        self.filename_var.trace_add("write", self._filename_changed)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.report_callback_exception = self._callback_error

    def _build(self):
        self.root.title("MP4 Cleaner")
        self.root.geometry("800x800")
        self.root.minsize(660, 740)
        self.root.configure(background="#f5f2ea")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f5f2ea")
        style.configure("TLabel", background="#f5f2ea", foreground="#253c38", font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Georgia", 27), foreground="#153f38")
        style.configure("Eyebrow.TLabel", font=("Segoe UI", 9, "bold"), foreground="#56736a")
        style.configure("Muted.TLabel", foreground="#5b6d67", font=("Segoe UI", 9))
        style.configure("Warning.TLabel", foreground="#84561f", font=("Segoe UI", 9))
        style.configure("TEntry", fieldbackground="#ffffff", padding=7, font=("Segoe UI", 10))
        style.configure("TCombobox", padding=6, font=("Segoe UI", 10))
        style.configure("TButton", padding=(13, 8), font=("Segoe UI", 10))
        style.configure("Primary.TButton", background="#19594b", foreground="#ffffff", padding=(21, 11))
        style.map("Primary.TButton", background=[("disabled", "#c5cec8"), ("active", "#124437")],
                  foreground=[("disabled", "#5d7069")])
        style.configure("Horizontal.TProgressbar", background="#26725e", troughcolor="#e3e6dc", thickness=5)

        body = ttk.Frame(self.root, padding=(28, 23))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(15, weight=1)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        ttk.Label(body, text="LOCAL FILES / LOSSLESS CLEANUP", style="Eyebrow.TLabel").grid(sticky="w")
        ttk.Label(body, text="A cleaner container.", style="Title.TLabel").grid(sticky="w", pady=(5, 3))
        ttk.Label(body, text="Remove identifying tags and known encoder data. Keep pictures and audio unchanged.",
                  style="Muted.TLabel", wraplength=700).grid(sticky="w", pady=(0, 19))

        ttk.Label(body, text="01   Input video").grid(sticky="w", pady=(0, 5))
        input_row = ttk.Frame(body)
        input_row.grid(sticky="ew")
        input_row.columnconfigure(0, weight=1)
        self.input_entry = ttk.Entry(input_row, textvariable=self.input_var)
        self.input_entry.grid(row=0, column=0, sticky="ew")
        self.input_button = ttk.Button(input_row, text="Browse...", command=self.browse_input)
        self.input_button.grid(row=0, column=1, padx=(9, 0))

        ttk.Label(body, text="02   Output folder", padding=(0, 15, 0, 5)).grid(sticky="w")
        folder_row = ttk.Frame(body)
        folder_row.grid(sticky="ew")
        folder_row.columnconfigure(0, weight=1)
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.grid(row=0, column=0, sticky="ew")
        self.folder_entry.bind("<FocusOut>", lambda event: self.remember_folder())
        self.folder_entry.bind("<Return>", lambda event: self.remember_folder())
        self.folder_button = ttk.Button(folder_row, text="Browse...", command=self.browse_folder)
        self.folder_button.grid(row=0, column=1, padx=(9, 0))

        ttk.Label(body, text="03   Output filename", padding=(0, 15, 0, 5)).grid(sticky="w")
        self.filename_entry = ttk.Entry(body, textvariable=self.filename_var)
        self.filename_entry.grid(sticky="ew")
        self.preview_label = ttk.Label(body, textvariable=self.preview_var, style="Muted.TLabel", wraplength=700)
        self.preview_label.grid(sticky="ew", pady=(5, 13))
        body.bind("<Configure>", lambda event: self.preview_label.configure(wraplength=max(250, event.width - 60)))

        action_row = ttk.Frame(body)
        action_row.grid(sticky="ew")
        action_row.columnconfigure(0, weight=1)
        self.mode_combo = ttk.Combobox(action_row, textvariable=self.mode_var, values=MODES, state="readonly", width=24)
        self.mode_combo.grid(row=0, column=0, sticky="w")
        self.clean_button = ttk.Button(action_row, text="Clean Video", style="Primary.TButton", command=self.start)
        self.clean_button.grid(row=0, column=1)

        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.progress.grid(sticky="ew", pady=(16, 8))
        ttk.Label(body, textvariable=self.status_var, wraplength=700).grid(sticky="ew")
        ttk.Label(body, textvariable=self.warning_var, style="Warning.TLabel", wraplength=700).grid(sticky="ew", pady=(3, 0))
        details_header = ttk.Frame(body)
        details_header.grid(sticky="ew", pady=(8, 5))
        details_header.columnconfigure(0, weight=1)
        ttk.Label(details_header, text="Result details", style="Eyebrow.TLabel").grid(row=0, column=0, sticky="w")
        self.open_button = ttk.Button(details_header, text="Open Output Folder", command=self.open_folder, state="disabled")
        self.open_button.grid(row=0, column=1)

        details = ttk.Frame(body)
        details.grid(sticky="nsew")
        details.columnconfigure(0, weight=1)
        details.rowconfigure(0, weight=1)
        self.details = tk.Text(details, height=5, wrap="word", state="disabled", background="#ffffff",
                               foreground="#314c43", font=("Consolas", 9), relief="flat", borderwidth=0,
                               padx=12, pady=10)
        self.details.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(details, orient="vertical", command=self.details.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.details.configure(yscrollcommand=scrollbar.set)
        ttk.Label(body, text="Visible marks remain unchanged. Proprietary invisible pixel/audio watermarks are not detected or removed.",
                  style="Muted.TLabel", wraplength=700).grid(sticky="ew", pady=(12, 0))
        self.controls = [self.input_entry, self.input_button, self.folder_entry, self.folder_button,
                         self.filename_entry, self.mode_combo, self.clean_button]
        self._write_details("Choose an MP4 and output folder. The folder is remembered on this computer.\n\n"
                            "Cleaning includes automatic verification before the output is finalized.")

    def _write_details(self, value: str):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", value)
        self.details.configure(state="disabled")

    def _generate_name(self):
        try:
            folder = existing_folder(self.folder_var.get())
        except (OSError, ValueError):
            folder = None
        self._setting_filename = True
        try:
            self.filename_var.set(generated_filename(folder))
            self._automatic_filename = True
        finally:
            self._setting_filename = False
        self._update_preview()

    def _input_changed(self, *unused):
        try:
            source = input_path(self.input_var.get())
        except (OSError, ValueError):
            return
        if not self.folder_var.get():
            self.folder_var.set(str(source.parent))
        self._generate_name()

    def _folder_changed(self, *unused):
        if self._automatic_filename and self.input_var.get():
            self._generate_name()
        self._update_preview()

    def _filename_changed(self, *unused):
        if not self._setting_filename:
            self._automatic_filename = False
        self._update_preview()

    def _update_preview(self):
        folder = self.folder_var.get()
        name = self.filename_var.get()
        self.preview_var.set(f"Save as: {Path(folder) / name}" if folder and name else "Choose a video and output folder.")

    def browse_input(self):
        if self.busy:
            return
        value = filedialog.askopenfilename(parent=self.root, title="Choose input video",
                                          filetypes=[("MP4 video", "*.mp4 *.m4v *.mov"), ("All files", "*.*")])
        if value:
            self.input_var.set(value)

    def browse_folder(self):
        if self.busy:
            return
        value = filedialog.askdirectory(parent=self.root, title="Choose output folder",
                                        initialdir=self.folder_var.get() or str(Path.home()), mustexist=True)
        if value:
            self.folder_var.set(value)
            self.remember_folder()

    def remember_folder(self):
        if self.busy:
            return
        try:
            folder = existing_folder(self.folder_var.get())
        except (OSError, ValueError):
            return
        if folder == self._last_remembered:
            return
        try:
            self.store.save_folder(folder)
            self._last_remembered = folder
            self.warning_var.set("")
        except (OSError, ValueError) as error:
            self.warning_var.set(f"Folder could not be remembered; cleaning still available. {error}")

    def _set_busy(self, value: bool):
        self.busy = value
        for control in self.controls:
            control.configure(state="disabled" if value else "normal")
        if not value:
            self.mode_combo.configure(state="readonly")
        self.open_button.configure(state="disabled" if value or self.last_output is None else "normal")
        if value:
            self.progress.start(14)
        else:
            self.progress.stop()

    def start(self):
        if self.busy:
            return
        try:
            source = input_path(self.input_var.get())
            folder = existing_folder(self.folder_var.get())
            name = validate_filename(self.filename_var.get())
            destination = output_path(source, str(folder / name), overwrite=True)
            overwrite = False
            if destination.exists():
                overwrite = messagebox.askyesno(
                    "Replace existing output?",
                    f"An output file already exists:\n\n{destination}\n\n"
                    "Replace it only after the new output passes verification?",
                    parent=self.root, default=messagebox.NO, icon=messagebox.WARNING,
                )
                if not overwrite:
                    return
            job = CleanJob(source, destination, self.mode_var.get() == MODES[1], overwrite)
        except (OSError, ValueError) as error:
            messagebox.showerror("Check input and output", str(error), parent=self.root)
            return
        self._setting_filename = True
        try:
            self.filename_var.set(name)
        finally:
            self._setting_filename = False
        self.remember_folder()
        self.last_output = None
        self._set_busy(True)
        self.status_var.set("Cleaning and verifying... Please keep this window open.")
        self._write_details(f"Input: {source}\nOutput: {destination}\nMode: {self.mode_var.get()}\n\n"
                            "Checking tools, cleaning metadata, and verifying encoded packets and full decode.\n"
                            "No cropping or re-encoding. This can take time for large videos.")
        self.worker = threading.Thread(target=self._run_job, args=(job,), name="mp4-cleaner", daemon=False)
        try:
            self.worker.start()
            self.poll_id = self.root.after(80, self.poll_results)
        except RuntimeError as error:
            self._set_busy(False)
            self.status_var.set("Could not start cleaning.")
            self._write_details(str(error))

    def _run_job(self, job: CleanJob):
        try:
            self.results.put((job, self.runner(job), None))
        except Exception as error:
            self.results.put((job, None, str(error)))

    def poll_results(self):
        self.poll_id = None
        try:
            job, report, error = self.results.get_nowait()
        except queue.Empty:
            if self.busy:
                self.poll_id = self.root.after(80, self.poll_results)
            return
        self._set_busy(False)
        if error is not None:
            self.status_var.set("Cleaning failed. No new output was finalized.")
            self._write_details(error)
            return
        if not report.get("ok"):
            self.status_var.set("Verification failed. No new output was finalized.")
            failures = report.get("verification", {}).get("failures", [])
            self._write_details("\n".join(failures) + "\n\n" + json.dumps(report, indent=2, ensure_ascii=True))
            return
        if not job.destination.is_file():
            self.status_var.set("Output file is missing after cleaning.")
            self._write_details("Cleanup reported success but output cannot be found. Check output folder permissions.")
            return
        self.last_output = job.destination
        self.open_button.configure(state="normal")
        self.status_var.set("Complete. Output verified; original unchanged.")
        verification = report.get("verification", {})
        media = verification.get("media", {})
        summary = [f"Saved: {job.destination}", f"Mode: {MODES[1] if job.metadata_only else MODES[0]}",
                   f"Removed encoder SEI messages: {len(report.get('removed_encoder_messages', []))}",
                   f"Original unchanged: {report.get('original_unchanged', 'unknown')}"]
        if "duration" in media:
            summary.append(f"Duration: {media['duration']} seconds; streams: {media['stream_count']}")
        summary.append("\nVerified result and remaining technical/unknown metadata:\n")
        self._write_details("\n".join(summary) + json.dumps(report, indent=2, ensure_ascii=True))

    def open_folder(self):
        if self.last_output is not None and not self.busy:
            try:
                open_directory(self.last_output.parent)
            except OSError as error:
                messagebox.showerror("Cannot open output folder", str(error), parent=self.root)

    def close(self):
        if self.busy:
            messagebox.showinfo("Cleaning in progress", "Wait for cleaning and verification to finish before closing.",
                                parent=self.root)
            return
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
            self.poll_id = None
        self.remember_folder()
        self.root.destroy()

    def _callback_error(self, kind, value, trace):
        self._write_details("".join(traceback.format_exception(kind, value, trace)))
        messagebox.showerror("Application error", str(value), parent=self.root)


def main() -> int:
    try:
        root = tk.Tk()
        root.withdraw()
        CleanerApp(root)
        root.deiconify()
        root.mainloop()
        return 0
    except Exception as error:
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"Cannot open MP4 Cleaner:\n{error}", "MP4 Cleaner", 16)
        else:
            raise
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
