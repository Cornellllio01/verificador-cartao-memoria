import ctypes
from ctypes import wintypes
import os
import queue
import random
import shutil
import string
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

SEED = 0x5A3C96E1
CHUNK_SIZE = 1024 * 1024  # 1 MiB
RESERVE_BYTES = 16 * 1024 * 1024  # 16 MiB de margem de segurança

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
CREATE_ALWAYS = 2
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_FLAG_NO_BUFFERING = 0x20000000
FILE_FLAG_WRITE_THROUGH = 0x80000000
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_READWRITE = 0x04
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE

_kernel32.WriteFile.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
_kernel32.WriteFile.restype = wintypes.BOOL

_kernel32.ReadFile.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
_kernel32.ReadFile.restype = wintypes.BOOL

_kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
_kernel32.FlushFileBuffers.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

_kernel32.VirtualAlloc.argtypes = [
    ctypes.c_void_p,
    ctypes.c_size_t,
    wintypes.DWORD,
    wintypes.DWORD,
]
_kernel32.VirtualAlloc.restype = ctypes.c_void_p

_kernel32.VirtualFree.argtypes = [
    ctypes.c_void_p,
    ctypes.c_size_t,
    wintypes.DWORD,
]
_kernel32.VirtualFree.restype = wintypes.BOOL

_kernel32.GetDiskFreeSpaceW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.GetDiskFreeSpaceW.restype = wintypes.BOOL


def get_sector_size(path: str) -> int:
    """Obtém o tamanho do setor do volume para alinhamento sem cache."""
    drive, _ = os.path.splitdrive(os.path.abspath(path))
    root = f"{drive}\\" if drive else path
    sectors_per_cluster = wintypes.DWORD(0)
    bytes_per_sector = wintypes.DWORD(0)
    free_clusters = wintypes.DWORD(0)
    total_clusters = wintypes.DWORD(0)
    ok = _kernel32.GetDiskFreeSpaceW(
        root,
        ctypes.byref(sectors_per_cluster),
        ctypes.byref(bytes_per_sector),
        ctypes.byref(free_clusters),
        ctypes.byref(total_clusters),
    )
    if ok and bytes_per_sector.value > 0:
        return max(4096, bytes_per_sector.value)
    return 4096


class AlignedBuffer:
    """Buffer alinhado à página de memória para E/S direta (FILE_FLAG_NO_BUFFERING)."""

    def __init__(self, size: int):
        self.size = size
        self.ptr = _kernel32.VirtualAlloc(
            None, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE
        )
        if not self.ptr:
            raise ctypes.WinError(ctypes.get_last_error())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.ptr:
            _kernel32.VirtualFree(self.ptr, 0, MEM_RELEASE)
            self.ptr = None


class Win32UnbufferedFile:
    """Acesso direto ao dispositivo no Windows sem passar pelo cache da RAM."""

    def __init__(self, path: str, mode: str):
        self.handle = INVALID_HANDLE_VALUE
        if mode == "w":
            access = GENERIC_WRITE
            disposition = CREATE_ALWAYS
            flags = (
                FILE_ATTRIBUTE_NORMAL
                | FILE_FLAG_NO_BUFFERING
                | FILE_FLAG_WRITE_THROUGH
            )
        elif mode == "r":
            access = GENERIC_READ
            disposition = OPEN_EXISTING
            flags = FILE_ATTRIBUTE_NORMAL | FILE_FLAG_NO_BUFFERING
        else:
            raise ValueError(f"Modo inválido: {mode}")

        handle = _kernel32.CreateFileW(
            path, access, 0, None, disposition, flags, None
        )
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def write_aligned(self, buf_ptr: int, size: int) -> int:
        written = wintypes.DWORD(0)
        ok = _kernel32.WriteFile(
            self.handle, buf_ptr, size, ctypes.byref(written), None
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return written.value

    def read_aligned(self, buf_ptr: int, size: int) -> int:
        read_bytes = wintypes.DWORD(0)
        ok = _kernel32.ReadFile(
            self.handle, buf_ptr, size, ctypes.byref(read_bytes), None
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return read_bytes.value

    def flush(self):
        if self.handle != INVALID_HANDLE_VALUE:
            if not _kernel32.FlushFileBuffers(self.handle):
                err = ctypes.get_last_error()
                if err != 1:
                    raise ctypes.WinError(err)

    def close(self):
        if self.handle != INVALID_HANDLE_VALUE:
            _kernel32.CloseHandle(self.handle)
            self.handle = INVALID_HANDLE_VALUE


def human_size(num_bytes: float) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


def get_volume_label(drive_root: str) -> str:
    buf = ctypes.create_unicode_buffer(256)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        drive_root, buf, len(buf), None, None, None, None, 0
    )
    return buf.value.strip() if ok else ""


def list_candidate_drives() -> list[tuple[str, str, int]]:
    """Retorna lista de (drive_root, descricao, free_bytes) no Windows."""
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    if mask <= 0:
        return []
    roots = [
        f"{letter}:\\"
        for idx, letter in enumerate(string.ascii_uppercase)
        if mask & (1 << idx)
    ]

    system_drive = os.environ.get("SystemDrive", "C:").upper().rstrip("\\") + "\\"
    drives = []
    for root in roots:
        if root.upper() == system_drive:
            continue
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(root)
        if drive_type not in (DRIVE_REMOVABLE, DRIVE_FIXED):
            continue
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            continue
        kind = "Removível" if drive_type == DRIVE_REMOVABLE else "Disco"
        label = get_volume_label(root)
        name_part = f" ({label})" if label else ""
        desc = (
            f"{root}{name_part} - [{kind}] "
            f"Livre: {human_size(usage.free)} / Total: {human_size(usage.total)}"
        )
        drives.append((root, desc, usage.free))
    return drives


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Verificador de Cartão de Memória / Pendrive")
        self.root.geometry("560x300")
        self.root.resizable(False, False)

        self.events: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.drives: list[tuple[str, str, int]] = []

        frame = ttk.Frame(root, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Unidade de destino:").grid(
            row=0, column=0, sticky="w"
        )
        self.drive_var = tk.StringVar()
        self.drive_combo = ttk.Combobox(
            frame, textvariable=self.drive_var, state="readonly", width=54
        )
        self.drive_combo.grid(row=1, column=0, sticky="we", pady=(4, 8))

        self.refresh_btn = ttk.Button(
            frame, text="Atualizar", command=self.refresh_drives
        )
        self.refresh_btn.grid(row=1, column=1, padx=(8, 0), pady=(4, 8))

        self.full_space_var = tk.BooleanVar(value=True)
        self.full_check = ttk.Checkbutton(
            frame,
            text="Testar todo o espaço livre (recomendado)",
            variable=self.full_space_var,
            command=self._toggle_size_entry,
        )
        self.full_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 6))

        size_row = ttk.Frame(frame)
        size_row.grid(row=3, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ttk.Label(size_row, text="Tamanho personalizado (MB):").pack(side="left")
        self.size_mb_var = tk.StringVar(value="1024")
        self.size_entry = ttk.Entry(
            size_row, textvariable=self.size_mb_var, width=12, state="disabled"
        )
        self.size_entry.pack(side="left", padx=(8, 0))

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 12))
        self.start_btn = ttk.Button(
            btn_row, text="Iniciar teste", command=self.start_test
        )
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(
            btn_row, text="Cancelar", command=self.cancel_test, state="disabled"
        )
        self.cancel_btn.pack(side="left", padx=(8, 0))

        self.progress = ttk.Progressbar(frame, maximum=100, length=520)
        self.progress.grid(row=5, column=0, columnspan=2, sticky="we", pady=(0, 8))

        self.status = ttk.Label(
            frame,
            text="Selecione uma unidade e clique em Iniciar teste.",
            wraplength=520,
        )
        self.status.grid(row=6, column=0, columnspan=2, sticky="w", pady=(0, 4))

        self.details = ttk.Label(frame, text="", wraplength=520)
        self.details.grid(row=7, column=0, columnspan=2, sticky="w")

        frame.columnconfigure(0, weight=1)

        self.refresh_drives()
        self.root.after(150, self.process_events)

    def _toggle_size_entry(self):
        state = "disabled" if self.full_space_var.get() else "normal"
        self.size_entry.config(state=state)

    def refresh_drives(self):
        self.drives = list_candidate_drives()
        if self.drives:
            self.drive_combo["values"] = [d[1] for d in self.drives]
            if self.drive_combo.current() < 0 or self.drive_combo.current() >= len(self.drives):
                self.drive_combo.current(0)
        else:
            self.drive_combo["values"] = []
            self.drive_var.set("")

    def start_test(self):
        idx = self.drive_combo.current()
        if idx < 0 or idx >= len(self.drives):
            messagebox.showwarning(
                "Nenhuma unidade",
                "Nenhuma unidade removível ou secundária selecionada.",
            )
            return

        drive_root, _, free_bytes = self.drives[idx]
        try:
            free_bytes = shutil.disk_usage(drive_root).free
        except OSError as exc:
            messagebox.showerror("Erro", f"Não foi possível acessar {drive_root}: {exc}")
            return

        if self.full_space_var.get():
            total_bytes = max(0, free_bytes - RESERVE_BYTES)
            if total_bytes <= 0:
                total_bytes = free_bytes
        else:
            try:
                mb = float(self.size_mb_var.get().replace(",", "."))
                if mb <= 0:
                    raise ValueError
                total_bytes = int(mb * 1024 * 1024)
            except ValueError:
                messagebox.showerror(
                    "Tamanho inválido", "Informe um tamanho em MB maior que zero."
                )
                return

        if total_bytes <= 0 or total_bytes > free_bytes:
            messagebox.showerror(
                "Espaço insuficiente",
                f"Espaço livre em {drive_root}: {human_size(free_bytes)}.",
            )
            return

        self.cancel_event.clear()
        self.progress["value"] = 0
        self.details.config(text="")
        self.status.config(text="Iniciando teste...")
        self.start_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")

        worker = threading.Thread(
            target=self.run_test, args=(drive_root, total_bytes), daemon=True
        )
        worker.start()

    def cancel_test(self):
        self.cancel_event.set()
        self.cancel_btn.config(state="disabled")
        self.status.config(text="Cancelando teste...")

    def run_test(self, drive_root: str, total_bytes: int):
        test_path = os.path.join(drive_root, f".card_test_{int(time.time())}.bin")
        started = time.time()
        try:
            sector_size = get_sector_size(drive_root)
            aligned_total = (total_bytes // sector_size) * sector_size
            if aligned_total <= 0:
                raise ValueError(
                    f"Tamanho mínimo para teste direto é {human_size(sector_size)}."
                )
            total_bytes = aligned_total

            with AlignedBuffer(CHUNK_SIZE) as buf:
                # GRAVAÇÃO DIRETA (sem cache da RAM)
                self.events.put((
                    "status",
                    "Etapa 1/2: gravando dados diretamente no cartão (sem cache)...",
                ))
                rng = random.Random(SEED)
                written = 0
                with Win32UnbufferedFile(test_path, "w") as f:
                    while written < total_bytes:
                        if self.cancel_event.is_set():
                            raise InterruptedError("Teste cancelado pelo usuário.")
                        amount = min(CHUNK_SIZE, total_bytes - written)
                        chunk = rng.randbytes(amount)
                        ctypes.memmove(buf.ptr, chunk, amount)
                        written_now = f.write_aligned(buf.ptr, amount)
                        if written_now != amount:
                            raise OSError(
                                f"Gravação incompleta no ponto {human_size(written)}."
                            )
                        written += amount
                        elapsed = max(time.time() - started, 0.001)
                        speed = written / elapsed
                        self.events.put((
                            "progress", written / total_bytes * 50,
                            f"Gravação: {human_size(written)} de {human_size(total_bytes)}"
                            f" | {human_size(speed)}/s"
                        ))
                    f.flush()

                # VERIFICAÇÃO DIRETA (lendo do dispositivo, sem cache da RAM)
                self.events.put((
                    "status",
                    "Etapa 2/2: lendo direto do cartão e verificando (sem cache)...",
                ))
                verify_started = time.time()
                rng = random.Random(SEED)
                checked = 0
                errors = 0
                first_error = None
                with Win32UnbufferedFile(test_path, "r") as f:
                    while checked < total_bytes:
                        if self.cancel_event.is_set():
                            raise InterruptedError("Teste cancelado pelo usuário.")
                        amount = min(CHUNK_SIZE, total_bytes - checked)
                        expected = rng.randbytes(amount)
                        read_now = f.read_aligned(buf.ptr, amount)
                        if read_now != amount:
                            errors += 1
                            first_error = first_error or (
                                f"Leitura incompleta no ponto {human_size(checked)}."
                            )
                            break
                        actual = ctypes.string_at(buf.ptr, read_now)
                        if actual != expected:
                            errors += 1
                            if first_error is None:
                                # Localiza aproximadamente o primeiro bloco com diferença.
                                first_error = (
                                    f"Dados diferentes encontrados perto de "
                                    f"{human_size(checked)}."
                                )
                        checked += amount
                        elapsed = max(time.time() - verify_started, 0.001)
                        speed = checked / elapsed
                        self.events.put((
                            "progress", 50 + checked / total_bytes * 50,
                            f"Verificação: {human_size(checked)} de {human_size(total_bytes)}"
                            f" | {human_size(speed)}/s"
                        ))

            elapsed = time.time() - started
            if errors:
                result = (
                    "FALHA: foram encontrados erros nos dados.\n"
                    f"{first_error}\n"
                    "O cartão pode estar defeituoso ou ter capacidade falsificada."
                )
                self.events.put(("done", "error", result, elapsed))
            else:
                result = (
                    f"APROVADO ({human_size(total_bytes)} testados): "
                    "todos os dados gravados foram lidos corretamente.\n"
                    "Isso confirma o espaço testado, não necessariamente qualquer "
                    "parte que não tenha recebido dados."
                )
                self.events.put(("done", "ok", result, elapsed))

        except InterruptedError as exc:
            self.events.put(("done", "cancel", str(exc), time.time() - started))
        except Exception as exc:
            self.events.put((
                "done", "error",
                f"Erro durante o teste: {exc}\nVerifique a unidade e a conexão.",
                time.time() - started
            ))
        finally:
            # Remove somente o arquivo temporário criado por esta execução.
            try:
                if os.path.exists(test_path):
                    os.remove(test_path)
            except OSError:
                self.events.put((
                    "status",
                    "Não foi possível apagar o arquivo de teste. "
                    f"Apague manualmente: {test_path}"
                ))

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "status":
                    self.status.config(text=event[1])
                elif kind == "progress":
                    self.progress["value"] = event[1]
                    self.details.config(text=event[2])
                elif kind == "done":
                    _, result_kind, result, elapsed = event
                    self.start_btn.config(state="normal")
                    self.cancel_btn.config(state="disabled")
                    self.status.config(text=result)
                    self.details.config(text=f"Tempo decorrido: {elapsed / 60:.1f} minutos")
                    if result_kind == "ok":
                        messagebox.showinfo("Teste concluído", result)
                    elif result_kind == "error":
                        messagebox.showerror("Resultado do teste", result)
                    else:
                        messagebox.showwarning("Teste cancelado", result)
                    self.refresh_drives()
        except queue.Empty:
            pass
        self.root.after(150, self.process_events)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Este programa foi feito para Windows.")
    root = tk.Tk()
    App(root)
    root.mainloop()
