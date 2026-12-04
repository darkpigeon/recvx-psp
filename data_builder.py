#!/usr/bin/env python3
"""RECVX-PSP data builder.

Builds the PSP ``data`` folder from a user-supplied USA disc image
(SLUS-20184) using the repository's own asset scripts, so the result is the
same as ``make assets``. Pick the ISO and an output folder; the tool writes
``<output folder>/data``.

    python3 data_builder.py                      # open the window
    python3 data_builder.py --iso recvx.iso --output /path/to/PSP/GAME/RECVX

Host requirements: Python 3.9+, make, a C compiler (cc/gcc/clang, or set
HOST_CC), and FFmpeg with libx264 and the ADS demuxer (on PATH, $FFMPEG,
--ffmpeg, or the optional imageio-ffmpeg package).
"""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / 'tools'
IS_WINDOWS = os.name == 'nt'
EXE_SUFFIX = '.exe' if IS_WINDOWS else ''
LIBRARY_SUFFIX = '.dll' if IS_WINDOWS else '.so'
# The portable (Windows) build ships prebuilt helpers and FFmpeg in host-bin/
# plus bundle.json, so users need no compiler, make or FFmpeg install.
HOST_BIN = ROOT / 'host-bin'
BUNDLED = (ROOT / 'bundle.json').is_file()
HOST_LIBRARY = (HOST_BIN / ('librecvx-test' + LIBRARY_SUFFIX)) if BUNDLED else ROOT / 'build/host/librecvx-test.so'
BUNDLED_HELPERS = ['librecvx-test' + LIBRARY_SUFFIX, 'libroom-assets' + LIBRARY_SUFFIX,
                   'libexpand-reference' + LIBRARY_SUFFIX, 'convert-psp-audio' + EXE_SUFFIX]
RUNTIME_FILES = ['mkiso.py', 'tools/prepare_psp_movies.py', 'tools/prepare_psp_boot_assets.py',
                 'tools/prepare_psp_assets.py', 'tools/prepare_psp_rooms.py', 'tools/prepare_psp_audio.py',
                 'tools/psp_afs.py', 'tools/psp_movie_mux.py', 'tools/scene_api.py',
                 'src/ps2/veronica/prog/ps2_dvd_image.c', 'src/ps2/veronica/prog/sdfunc.c']
DEFAULT_ROOMS = 'RM_0000.RDX,RM_0010.RDX,RM_0020.RDX,RM_0030.RDX'
APP_TITLE = 'RECVX-PSP data builder'
# Keep helper processes from flashing console windows on Windows.
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if IS_WINDOWS else 0


def bundle_info():
    try:
        return json.loads((ROOT / 'bundle.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

# Share of the progress bar given to each step; movie encoding dominates.
WEIGHTS = {'check': 2, 'library': 5, 'movies': 63, 'boot': 20, 'rooms': 10}


class BuildError(Exception):
    """A failure with a message meant for the user."""


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Environment checks
# --------------------------------------------------------------------------

def find_compiler():
    for candidate in (os.environ.get('HOST_CC'), 'cc', 'gcc', 'clang'):
        if candidate and shutil.which(candidate):
            return candidate
    return None


def ffmpeg_features(path):
    """Return (has_libx264, has_ads_demuxer) for an FFmpeg executable."""
    def listing(kind):
        try:
            result = subprocess.run([path, '-hide_banner', kind], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                    text=True, encoding='utf-8', errors='replace', timeout=60,
                                    creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return ''
        return result.stdout
    x264 = re.search(r'^\s*V\S*\s+libx264\b', listing('-encoders'), re.M) is not None
    ads = re.search(r'^\s*D\S*\s+ads\b', listing('-demuxers'), re.M) is not None
    return x264, ads


def ffmpeg_candidates(explicit=None):
    """Same search order as tools/prepare_psp_movies.py, after any bundled copy."""
    bundled = str(HOST_BIN / ('ffmpeg' + EXE_SUFFIX)) if BUNDLED else None
    candidates = [explicit, bundled, os.environ.get('FFMPEG'), shutil.which('ffmpeg')]
    try:
        import imageio_ffmpeg
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    seen = []
    for candidate in candidates:
        if candidate and candidate not in seen and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            seen.append(candidate)
    return seen


def find_ffmpeg(explicit=None):
    """Pick the first FFmpeg that can encode the movies, or explain why none can."""
    if explicit and not (Path(explicit).is_file() and os.access(explicit, os.X_OK)):
        raise BuildError(f'FFmpeg not found or not executable: {explicit}')
    problems = []
    for candidate in ffmpeg_candidates(explicit):
        x264, ads = ffmpeg_features(candidate)
        if x264 and ads:
            return candidate
        missing = ' and '.join(name for name, ok in (('libx264', x264), ('the ADS demuxer', ads)) if not ok)
        if explicit and candidate == explicit:
            raise BuildError(f'{candidate} is missing {missing}. Use a full FFmpeg build.')
        problems.append(f'{candidate} (missing {missing})')
    if problems:
        raise BuildError('No usable FFmpeg found. Checked: ' + '; '.join(problems) +
                         '. Install a full FFmpeg build, or choose one with the FFmpeg field / --ffmpeg.')
    raise BuildError('FFmpeg not found. Install FFmpeg (with libx264), put it on PATH, '
                     'or choose it with the FFmpeg field / --ffmpeg.')


def room_selection():
    """Mirror the Makefile's default ROOMS list (recorded in bundle.json when packaged)."""
    if BUNDLED and bundle_info().get('rooms'):
        return bundle_info()['rooms']
    try:
        match = re.search(r'^ROOMS\s*\?=\s*(\S+)\s*$', (ROOT / 'Makefile').read_text(), re.M)
    except OSError:
        match = None
    return match.group(1) if match else DEFAULT_ROOMS


def check_host():
    """Return (compiler, make) or raise BuildError listing everything missing."""
    problems = []
    if BUNDLED:
        missing = [name for name in RUNTIME_FILES if not (ROOT / name).is_file()]
        missing += ['host-bin/' + name for name in BUNDLED_HELPERS if not (HOST_BIN / name).is_file()]
        if missing:
            raise BuildError('This copy of the data builder is incomplete (missing: ' + ', '.join(missing) +
                             '). Extract the whole download again; some antivirus tools quarantine files.')
        return None, None
    if IS_WINDOWS:
        raise BuildError('From a source checkout the asset scripts need a Unix-like host. Use the '
                         'Windows download of the data builder, or run this inside WSL.')
    if sys.version_info < (3, 9):
        problems.append(f'Python 3.9 or newer is required (this is {sys.version.split()[0]}).')
    compiler = find_compiler()
    if not compiler:
        problems.append('No C compiler found (cc, gcc or clang). Install build tools '
                        '(e.g. "build-essential" on Ubuntu, Xcode Command Line Tools on macOS).')
    make = shutil.which('make') or shutil.which('gmake')
    if not make:
        problems.append('"make" was not found. Install it with your build tools.')
    for required in ('tools/prepare_psp_movies.py', 'tools/prepare_psp_boot_assets.py',
                     'tools/prepare_psp_assets.py', 'mkiso.py', 'Makefile'):
        if not (ROOT / required).is_file():
            problems.append(f'Repository file missing: {required}. Run this tool from a full checkout.')
    if not (ROOT / 'include/recvx-decomp-katana').is_dir() or not any((ROOT / 'include/recvx-decomp-katana').iterdir()):
        problems.append('Git submodules are missing. Run: git submodule update --init --recursive')
    if problems:
        raise BuildError('\n'.join(problems))
    return compiler, make


def inspect_iso(path):
    """Validate the disc image and return the number of movies on it."""
    path = Path(path)
    if not path.is_file():
        raise BuildError(f'Disc image not found: {path}')
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import mkiso
    try:
        with path.open('rb') as iso:
            if not mkiso.check_pvd(iso, mkiso.LAYER0_PVD_LOCATION):
                raise BuildError('This file is not an ISO-9660 disc image. Dump the DVD to a plain '
                                 '.iso file (BIN/CUE, CHD, CSO and ZIP are not supported).')
            try:
                mkiso.check_iso(iso)
            except AssertionError:
                raise BuildError('The image size does not match its volume descriptor. The dump '
                                 'is incomplete or not a plain single-layer ISO; dump it again.')
            entries = mkiso.dump_dir_records(iso, mkiso.LAYER0_PVD_LOCATION, 0).files
    except BuildError:
        raise
    except (OSError, struct.error, ValueError, IndexError, AssertionError, SystemExit) as error:
        # mkiso reports some layouts with assert/exit(); keep the window alive.
        detail = f': {error}' if str(error) and not isinstance(error, SystemExit) else ''
        raise BuildError(f'Could not read the disc image{detail}. Make sure it is an unmodified '
                         'plain .iso dump of the USA disc.')
    names = {entry.path.name.upper() for entry in entries}
    if 'SLUS_201.84' not in names:
        raise BuildError('This is not the USA release of Resident Evil Code: Veronica X '
                         '(SLUS-20184). Only the USA disc is supported.')
    return sum(1 for name in names if re.fullmatch(r'MV_\d{3}\.PSS', name))


def check_output(folder):
    folder = Path(folder).expanduser().resolve()
    if not str(folder).strip():
        raise BuildError('Choose an output folder.')
    data = folder if folder.name == 'data' else folder / 'data'
    try:
        data.mkdir(parents=True, exist_ok=True)
        probe = data / '.write-test'
        probe.write_bytes(b'')
        probe.unlink()
    except OSError as error:
        raise BuildError(f'Cannot write to {data}: {error}')
    return data


def helper_python():
    """Console Python for child scripts (pythonw gives them no usable stdout)."""
    executable = Path(sys.executable)
    if executable.name.lower() == 'pythonw.exe' and (executable.parent / 'python.exe').is_file():
        return str(executable.parent / 'python.exe')
    return sys.executable


def data_folder_for(folder):
    folder = Path(folder).expanduser().resolve()
    return folder if folder.name == 'data' else folder / 'data'


# --------------------------------------------------------------------------
# Build pipeline
# --------------------------------------------------------------------------

class Builder:
    """Runs the asset steps; reports through on_log(str) and on_progress(fraction, status)."""

    def __init__(self, iso, output, ffmpeg=None, on_log=print, on_progress=None):
        self.iso = Path(iso).expanduser().resolve()
        self.output = output
        self.ffmpeg = ffmpeg or None
        self.on_log = on_log
        self.on_progress = on_progress or (lambda fraction, status: None)
        self._process = None
        self._cancelled = threading.Event()
        self._done = 0.0

    # -- progress helpers
    def _report(self, step, fraction, status):
        total = sum(WEIGHTS.values())
        self.on_progress(min(1.0, (self._done + WEIGHTS[step] * max(0.0, min(1.0, fraction))) / total), status)

    def _finish(self, step):
        self._done += WEIGHTS[step]

    def cancel(self):
        self._cancelled.set()
        process = self._process
        if process and process.poll() is None:
            try:
                if IS_WINDOWS:  # stop the whole tree, including FFmpeg
                    subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=NO_WINDOW)
                else:
                    os.killpg(process.pid, signal.SIGTERM)  # also stops FFmpeg children
            except (OSError, AttributeError):
                process.terminate()

    def _check_cancel(self):
        if self._cancelled.is_set():
            raise Cancelled()

    def _run(self, label, command, env, on_line=None):
        self._check_cancel()
        self.on_log('$ ' + shlex.join(map(str, command)))
        options = {'creationflags': NO_WINDOW} if IS_WINDOWS else {'start_new_session': True}
        try:
            self._process = subprocess.Popen(
                [str(part) for part in command], cwd=ROOT, env=env, text=True, bufsize=1,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding='utf-8', errors='replace', **options)
        except OSError as error:
            raise BuildError(f'{label} could not start: {error}')
        tail = []
        for line in self._process.stdout:
            line = line.rstrip('\r\n')
            self.on_log(line)
            tail = (tail + [line])[-5:]
            if on_line:
                on_line(line)
        code = self._process.wait()
        self._process = None
        self._check_cancel()
        if code != 0:
            hint = ''
            if any('No space left' in line for line in tail):
                hint = ' The output drive is full.'
            raise BuildError(f'{label} failed (exit code {code}).{hint} See the log for details.')

    def run(self):
        start = time.monotonic()
        # 1. Checks
        self._report('check', 0, 'Checking tools and disc image...')
        compiler, make = check_host()
        ffmpeg = find_ffmpeg(self.ffmpeg)
        if BUNDLED:
            self.on_log(f'Data builder {bundle_info().get("version", "")} (prebuilt helpers)\nFFmpeg: {ffmpeg}')
        else:
            self.on_log(f'C compiler: {compiler}\nmake: {make}\nFFmpeg: {ffmpeg}')
        movie_count = inspect_iso(self.iso)
        self.on_log(f'Disc OK: USA SLUS-20184, {movie_count} movies')
        data = check_output(self.output)
        self.on_log(f'Writing to: {data}')
        self._finish('check')

        env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        if BUNDLED:
            env['RECVX_HOST_BIN'] = str(HOST_BIN)
        else:
            env['HOST_CC'] = compiler
        python = [helper_python(), '-u']

        # 2. Host decoder library used by the room packager (same as `make assets`)
        if BUNDLED:
            self._finish('library')
        else:
            self._build_library(compiler, make, env)

        self._movies_boot_rooms(data, ffmpeg, movie_count, python, env)

        minutes, seconds = divmod(int(time.monotonic() - start), 60)
        self.on_progress(1.0, f'Done in {minutes}m {seconds:02d}s')
        self.on_log(f'\nDone. Copy {data} next to EBOOT.PBP on the memory stick '
                    f'(e.g. PSP/GAME/RECVX/EBOOT.PBP and PSP/GAME/RECVX/data).')
        return data

    def _build_library(self, compiler, make, env):
        self._report('library', 0, 'Compiling host helper library...')
        with tempfile.TemporaryDirectory(prefix='recvx-pspsdk-stub-') as stub:
            # The Makefile insists on a PSP SDK even for host targets; this
            # target does not use it, so point it at an empty stub.
            (Path(stub) / 'lib').mkdir()
            (Path(stub) / 'lib/build.mak').write_text('')
            self._run('Compiling the host library',
                      [make, '-C', ROOT, f'PSPSDK={stub}', f'HOST_CC={compiler}',
                       HOST_LIBRARY.relative_to(ROOT).as_posix()], env)
        self._finish('library')

    def _movies_boot_rooms(self, data, ffmpeg, movie_count, python, env):
        # 3. Movies
        seen = set()

        def movie_line(line):
            match = re.match(r'(MV_\d{3}):', line)
            if match:
                seen.add(match.group(1))
                self._report('movies', len(seen) / max(1, movie_count),
                             f'Converting movies ({len(seen)}/{movie_count})...')
        self._report('movies', 0, f'Converting movies (0/{movie_count})...')
        self._run('Movie conversion', python + [TOOLS / 'prepare_psp_movies.py', '--iso', self.iso,
                                                '--output', data, '--ffmpeg', ffmpeg], env, movie_line)
        self._finish('movies')

        # 4. Boot archives, every room, and audio
        def boot_line(line):
            match = re.search(r'(\d+)/(\d+) rooms', line)
            if match:
                self._report('boot', 0.1 + 0.8 * int(match.group(1)) / max(1, int(match.group(2))),
                             f'Packaging game archives (rooms {match.group(1)}/{match.group(2)})...')
            elif line.startswith('Packaged '):
                self._report('boot', 0.9, 'Converting game audio...')
        self._report('boot', 0, 'Packaging game archives...')
        self._run('Game archive packaging', python + [TOOLS / 'prepare_psp_boot_assets.py',
                                                       '--iso', self.iso, '--output', data], env, boot_line)
        self._finish('boot')

        # 5. Room scenes, meshes and textures
        def room_line(line):
            match = re.search(r'Validated (\d+)/(\d+) rooms', line)
            if match:
                self._report('rooms', int(match.group(1)) / max(1, int(match.group(2))),
                             f'Validating rooms ({match.group(1)}/{match.group(2)})...')
        self._report('rooms', 0, 'Preparing rooms...')
        self._run('Room preparation', python + [TOOLS / 'prepare_psp_assets.py', '--iso', self.iso,
                                                 '--rooms', room_selection(), '--keep-other-rooms',
                                                 '--library', HOST_LIBRARY, '--output', data], env, room_line)
        self._finish('rooms')


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def run_cli(args):
    last = [-1]

    def progress(fraction, status):
        percent = int(fraction * 100)
        if percent != last[0]:
            last[0] = percent
            print(f'[{percent:3d}%] {status}', flush=True)

    builder = Builder(args.iso, args.output, args.ffmpeg, on_log=lambda s: print(s, flush=True),
                      on_progress=progress)
    try:
        builder.run()
    except KeyboardInterrupt:
        builder.cancel()
        print('\nCancelled. Run again to resume; finished movies are reused.', file=sys.stderr)
        return 130
    except BuildError as error:
        print(f'\nERROR: {error}', file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from tkinter.scrolledtext import ScrolledText

    if IS_WINDOWS:
        try:  # crisp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    version = bundle_info().get('version') if BUNDLED else None
    root.title(f'{APP_TITLE} ({version})' if version else APP_TITLE)
    if IS_WINDOWS and (ROOT / 'icon.ico').is_file():
        try:
            root.iconbitmap(default=str(ROOT / 'icon.ico'))
        except tk.TclError:
            pass
    root.minsize(640, 460)
    events = queue.Queue()
    state = {'builder': None, 'thread': None, 'data': None}

    default_iso = ROOT / 'recvx.iso'
    iso_var = tk.StringVar(value=str(default_iso) if default_iso.is_file() else '')
    out_var = tk.StringVar(value='' if BUNDLED else str(ROOT / 'build/psp'))
    ffmpeg_var = tk.StringVar(value='')
    target_var = tk.StringVar()
    status_var = tk.StringVar(value='Choose your USA disc image and an output folder.')
    detected = ffmpeg_candidates()

    frame = ttk.Frame(root, padding=12)
    frame.pack(fill='both', expand=True)
    frame.columnconfigure(1, weight=1)

    def browse_iso():
        initial = Path(iso_var.get()).parent if iso_var.get() else Path.home()
        path = filedialog.askopenfilename(
            parent=root, title='Choose the Code: Veronica X (USA) disc image',
            initialdir=str(initial if initial.is_dir() else Path.home()),
            filetypes=[('Disc images', '*.iso *.ISO'), ('All files', '*')])
        if path:
            iso_var.set(path)

    def browse_output():
        initial = Path(out_var.get()) if out_var.get() else Path.home()
        path = filedialog.askdirectory(
            parent=root, title='Choose where to create the data folder',
            initialdir=str(initial if initial.is_dir() else Path.home()), mustexist=False)
        if path:
            out_var.set(path)

    def browse_ffmpeg():
        path = filedialog.askopenfilename(parent=root, title='Choose the FFmpeg program')
        if path:
            ffmpeg_var.set(path)

    rows = [('Disc image (USA ISO):', iso_var, browse_iso),
            ('Output folder:', out_var, browse_output),
            ('FFmpeg (optional):', ffmpeg_var, browse_ffmpeg)]
    entries = []
    buttons = []
    for row, (label, var, command) in enumerate(rows):
        ttk.Label(frame, text=label).grid(row=row * 2, column=0, sticky='w', pady=(6, 0))
        entry = ttk.Entry(frame, textvariable=var)
        entry.grid(row=row * 2, column=1, sticky='ew', padx=6, pady=(6, 0))
        button = ttk.Button(frame, text='Browse...', command=command)
        button.grid(row=row * 2, column=2, pady=(6, 0))
        entries.append(entry)
        buttons.append(button)

    ttk.Label(frame, textvariable=target_var, foreground='gray40').grid(
        row=3, column=1, columnspan=2, sticky='w', padx=6)
    if BUNDLED:
        ffmpeg_hint = 'Leave empty to use the included FFmpeg'
    else:
        ffmpeg_hint = f'Leave empty to use {detected[0]}' if detected else 'Not found automatically; choose ffmpeg here'
    ttk.Label(frame, text=ffmpeg_hint, foreground='gray40').grid(
        row=5, column=1, columnspan=2, sticky='w', padx=6)

    def update_target(*_):
        value = out_var.get().strip()
        target_var.set(f'Creates: {data_folder_for(value)}' if value else '')
    out_var.trace_add('write', update_target)
    update_target()

    actions = ttk.Frame(frame)
    actions.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(12, 6))
    actions.columnconfigure(3, weight=1)
    build_button = ttk.Button(actions, text='Build data folder')
    cancel_button = ttk.Button(actions, text='Cancel', state='disabled')
    open_button = ttk.Button(actions, text='Open output folder', state='disabled')
    build_button.grid(row=0, column=0)
    cancel_button.grid(row=0, column=1, padx=6)
    open_button.grid(row=0, column=2)

    progress = ttk.Progressbar(frame, maximum=1000)
    progress.grid(row=7, column=0, columnspan=3, sticky='ew')
    ttk.Label(frame, textvariable=status_var).grid(row=8, column=0, columnspan=3, sticky='w', pady=(4, 6))

    log = ScrolledText(frame, height=14, wrap='word', state='disabled', font='TkFixedFont')
    log.grid(row=9, column=0, columnspan=3, sticky='nsew')
    frame.rowconfigure(9, weight=1)

    def append(text):
        log.configure(state='normal')
        log.insert('end', text + '\n')
        if int(log.index('end-1c').split('.')[0]) > 5000:
            log.delete('1.0', '1000.0')
        log.see('end')
        log.configure(state='disabled')

    def set_running(running):
        for widget in entries + buttons:
            widget.configure(state='disabled' if running else 'normal')
        build_button.configure(state='disabled' if running else 'normal')
        cancel_button.configure(state='normal' if running else 'disabled')

    def worker(builder):
        try:
            events.put(('done', builder.run()))
        except Cancelled:
            events.put(('cancelled', None))
        except BuildError as error:
            events.put(('error', str(error)))
        except Exception as error:  # unexpected: still report instead of dying silently
            events.put(('error', f'Unexpected error: {error!r}'))

    def start():
        iso, output = iso_var.get().strip(), out_var.get().strip()
        if not iso:
            messagebox.showwarning(APP_TITLE, 'Choose the disc image first.', parent=root)
            return
        if not output:
            messagebox.showwarning(APP_TITLE, 'Choose an output folder first.', parent=root)
            return
        log.configure(state='normal')
        log.delete('1.0', 'end')
        log.configure(state='disabled')
        progress['value'] = 0
        open_button.configure(state='disabled')
        builder = Builder(iso, output, ffmpeg_var.get().strip() or None,
                          on_log=lambda s: events.put(('log', s)),
                          on_progress=lambda f, s: events.put(('progress', (f, s))))
        state['builder'] = builder
        state['thread'] = threading.Thread(target=worker, args=(builder,), daemon=True)
        set_running(True)
        state['thread'].start()

    def cancel():
        if state['builder']:
            status_var.set('Cancelling...')
            state['builder'].cancel()

    def open_output():
        folder = state['data'] or data_folder_for(out_var.get().strip())
        try:
            if IS_WINDOWS:
                os.startfile(str(folder))
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(folder)])
        except OSError:
            messagebox.showinfo(APP_TITLE, f'The data folder is at:\n{folder}', parent=root)

    def poll():
        try:
            while True:
                kind, value = events.get_nowait()
                if kind == 'log':
                    append(value)
                elif kind == 'progress':
                    progress['value'] = value[0] * 1000
                    status_var.set(value[1])
                elif kind == 'done':
                    state['data'] = value
                    set_running(False)
                    open_button.configure(state='normal')
                    messagebox.showinfo(APP_TITLE, f'The data folder is ready:\n{value}\n\n'
                                        'Copy it next to EBOOT.PBP on your memory stick.', parent=root)
                elif kind == 'cancelled':
                    set_running(False)
                    status_var.set('Cancelled. Build again to resume; finished movies are reused.')
                elif kind == 'error':
                    set_running(False)
                    status_var.set('Failed. See the message and log.')
                    append('\nERROR: ' + value)
                    messagebox.showerror(APP_TITLE, value, parent=root)
        except queue.Empty:
            pass
        root.after(100, poll)

    def close():
        thread = state['thread']
        if thread and thread.is_alive():
            if not messagebox.askyesno(APP_TITLE, 'A build is running. Stop it and quit?', parent=root):
                return
            state['builder'].cancel()
            thread.join(timeout=10)
        root.destroy()

    build_button.configure(command=start)
    cancel_button.configure(command=cancel)
    open_button.configure(command=open_output)
    root.protocol('WM_DELETE_WINDOW', close)
    root.after(100, poll)
    root.mainloop()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--iso', type=Path, help='USA disc image (SLUS-20184)')
    parser.add_argument('--output', type=Path,
                        help='folder to create "data" in (used as-is if it is already named "data")')
    parser.add_argument('--ffmpeg', help='FFmpeg executable with libx264 and the ADS demuxer')
    args = parser.parse_args(argv)
    if args.iso or args.output:
        if not (args.iso and args.output):
            parser.error('--iso and --output are both required on the command line')
        return run_cli(args)
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print('The window needs Tkinter, which this Python does not include\n'
              '(Ubuntu/Debian: sudo apt install python3-tk; macOS: use the python.org installer).\n'
              'Or use the command line:\n'
              '  python3 data_builder.py --iso recvx.iso --output /path/to/folder', file=sys.stderr)
        return 2
    return run_gui()


if __name__ == '__main__':
    sys.exit(main())
