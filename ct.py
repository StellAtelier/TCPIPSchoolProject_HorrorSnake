# -*- coding: utf-8 -*-
import sys
import subprocess


import importlib


def _ensure_package(import_name, pip_name=None):
    try:
        return importlib.import_module(import_name)
    except ImportError:
        pkg = pip_name or import_name
        print(f'找不到套件 {pkg}，正在嘗試安裝...')
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', pkg])
        return importlib.import_module(import_name)


# 確認所有套件都可用（若為缺少之第三方套件會自動安裝）
threading = _ensure_package('threading')
socket = _ensure_package('socket')
os = _ensure_package('os')
time = _ensure_package('time')
random = _ensure_package('random')
json = _ensure_package('json')
secrets = _ensure_package('secrets')
string = _ensure_package('string')
collections = _ensure_package('collections')
deque = collections.deque

if os.name == 'nt':
    msvcrt = _ensure_package('msvcrt')
    ctypes = _ensure_package('ctypes')
    wintypes = _ensure_package('ctypes.wintypes')
else:
    termios = _ensure_package('termios')
    tty = _ensure_package('tty')
    select = _ensure_package('select')

BUFFER_SIZE = 4096
remote_addr = ('127.0.0.1', 6000)
PLAYER_ID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'player_id.txt')
PLAYER_ID_LENGTH = 16


def get_or_create_player_id():
    if os.path.exists(PLAYER_ID_FILE):
        try:
            with open(PLAYER_ID_FILE, 'r', encoding='utf-8') as f:
                pid = f.read().strip()
                if len(pid) == PLAYER_ID_LENGTH and pid.isalnum():
                    return pid
        except OSError:
            pass
    alphabet = string.ascii_letters + string.digits
    pid = ''.join(secrets.choice(alphabet) for _ in range(PLAYER_ID_LENGTH))
    try:
        with open(PLAYER_ID_FILE, 'w', encoding='utf-8') as f:
            f.write(pid)
    except OSError:
        pass
    return pid


PLAYER_ID = get_or_create_player_id()

# 遊戲棋盤設定（含外牆）
BOARD_W = 22
BOARD_H = 14
TICK_INTERVAL = 0.14          # 蛇每一步移動間隔（秒）
FAIL_BUFFER_SECONDS = 0.10    # 判定失敗到發送 fail 前的緩衝期

# 全形顯示字元
CHAR_WALL = '牆'
CHAR_FRUIT = '果'
CHAR_HEAD = '蛇'
CHAR_BODY = '身'
CHAR_EMPTY = '　'  # 全形空格
CHAR_BANG = '！'   # 全形驚嘆號

HINT_TEXT = (
    'Hint : 如果看到danger期才斷線感覺來不及的話 , '
    '記得warning期斷線也是有分數的 , 可以適當的用穩妥些的打法'
)

OPPOSITE = {
    'UP': 'DOWN',
    'DOWN': 'UP',
    'LEFT': 'RIGHT',
    'RIGHT': 'LEFT',
}
DIR_DELTA = {
    'UP': (0, -1),
    'DOWN': (0, 1),
    'LEFT': (-1, 0),
    'RIGHT': (1, 0),
}
KEY_TO_DIR = {
    'w': 'UP', 'ｗ': 'UP', 'i': 'UP', 'ｉ': 'UP',
    's': 'DOWN', 'ｓ': 'DOWN', 'k': 'DOWN', 'ｋ': 'DOWN',
    'a': 'LEFT', 'ａ': 'LEFT', 'j': 'LEFT', 'ｊ': 'LEFT',
    'd': 'RIGHT', 'ｄ': 'RIGHT', 'l': 'RIGHT', 'ｌ': 'RIGHT',
}

# Windows 實體虛擬鍵碼表（直接讀取硬體按鍵狀態，完全繞過中文/非英文輸入法組字攔截）
WIN_VK_MAP = {
    0x57: 'w', 0x49: 'i', 0x26: 'w',  # W, I, ArrowUp
    0x53: 's', 0x4B: 'k', 0x28: 's',  # S, K, ArrowDown
    0x41: 'a', 0x4A: 'j', 0x25: 'a',  # A, J, ArrowLeft
    0x44: 'd', 0x4C: 'l', 0x27: 'd',  # D, L, ArrowRight
    0x52: 'r', 0x4E: 'n', 0x4D: 'm',  # R, N, M
}
_win_prev_vk_state = {vk: False for vk in WIN_VK_MAP}
_win_pending_keys = deque()
_win_orig_console_mode = None
_win_stdin_handle = None

# 網路與狀態同步
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

running = True
state_lock = threading.Lock()
state_ready = threading.Event()
board_ready = threading.Event()
saved_ready = threading.Event()

server_state = {
    'score': 0,
    'fruits': 0,
    'length': 3,
    'dodges': 0,
    'status': 'normal',
    'reason': '',
}
board_data = []
saved_msg = ''

# POSIX 終端機原始設定
_orig_term_settings = None


_win_api_ready = False


def _init_win_api():
    """正確宣告 64 位元 Windows API 參數與回傳型別，避免 HANDLE 截斷導致 SetConsoleMode 失敗。"""
    global _win_api_ready
    if os.name != 'nt' or _win_api_ready:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32

        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE

        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL

        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL

        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE

        kernel32.GetConsoleWindow.argtypes = []
        kernel32.GetConsoleWindow.restype = wintypes.HWND

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = wintypes.SHORT

        _win_api_ready = True
    except Exception:
        pass


def _get_console_input_handle():
    global _win_stdin_handle
    if _win_stdin_handle is not None:
        return _win_stdin_handle
    kernel32 = ctypes.windll.kernel32
    STD_INPUT_HANDLE = -10
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
    mode = wintypes.DWORD()
    if handle and handle != INVALID_HANDLE_VALUE and kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        _win_stdin_handle = handle
        return _win_stdin_handle
    # 備援：直接開啟 CONIN$ 取得真正的控制台輸入控制代碼
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    OPEN_EXISTING = 3
    handle = kernel32.CreateFileW(
        'CONIN$', GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None,
    )
    if handle and handle != INVALID_HANDLE_VALUE:
        _win_stdin_handle = handle
        return _win_stdin_handle
    return None


def _set_windows_quick_edit(enable=False):
    """停用 Windows 終端機快速編輯模式（QuickEdit）與滑鼠選取，防止滑鼠點選導致程式暫停。"""
    global _win_orig_console_mode
    if os.name != 'nt':
        return
    ENABLE_MOUSE_INPUT = 0x0010
    ENABLE_INSERT_MODE = 0x0020
    ENABLE_QUICK_EDIT_MODE = 0x0040
    ENABLE_EXTENDED_FLAGS = 0x0080
    try:
        _init_win_api()
        kernel32 = ctypes.windll.kernel32
        handle = _get_console_input_handle()
        if not handle:
            return
        if _win_orig_console_mode is None:
            orig_mode = wintypes.DWORD()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(orig_mode)):
                return
            _win_orig_console_mode = orig_mode.value
        if enable:
            # 還原時同樣保留 ENABLE_EXTENDED_FLAGS 才能正確把 QuickEdit 改回去
            restore_mode = _win_orig_console_mode | ENABLE_EXTENDED_FLAGS
            kernel32.SetConsoleMode(handle, restore_mode)
        else:
            new_mode = (
                _win_orig_console_mode
                & ~(ENABLE_QUICK_EDIT_MODE | ENABLE_INSERT_MODE | ENABLE_MOUSE_INPUT)
            ) | ENABLE_EXTENDED_FLAGS
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def flush_stdin_buffer():
    """清空殘留於標準輸入緩衝區的按鍵（含輸入法暫存字元）。"""
    if os.name == 'nt':
        try:
            while msvcrt.kbhit():
                msvcrt.getwch()
        except Exception:
            pass
    else:
        try:
            while True:
                dr, _, _ = select.select([sys.stdin], [], [], 0)
                if not dr:
                    break
                sys.stdin.read(1)
        except Exception:
            pass


def _is_console_focused():
    """
    判斷目前終端機是否位於前景：
    - Windows Terminal (WT_SESSION) 或 VS Code / IDE 內建終端機的 GetConsoleWindow()
      回傳的是隱藏的虛擬控制台 (PseudoConsole)，與前景視窗控制代碼不同，
      因此偵測到隱藏視窗或 WT_SESSION 時直接放行，避免所有按鍵被吃掉。
    - 傳統獨立 conhost 視窗則正常比對前景視窗，避免切視窗打字誤控。
    """
    if os.name != 'nt':
        return True
    try:
        if os.environ.get('WT_SESSION') or os.environ.get('TERM_PROGRAM'):
            return True
        _init_win_api()
        console_hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not console_hwnd:
            return True
        if not ctypes.windll.user32.IsWindowVisible(console_hwnd):
            return True
        foreground_hwnd = ctypes.windll.user32.GetForegroundWindow()
        return foreground_hwnd == console_hwnd
    except Exception:
        return True


_BaseStruct = ctypes.Structure if os.name == 'nt' else object


class _COORD(_BaseStruct):
    _fields_ = [('X', ctypes.c_short), ('Y', ctypes.c_short)] if os.name == 'nt' else []


class _SMALL_RECT(_BaseStruct):
    _fields_ = [
        ('Left', ctypes.c_short), ('Top', ctypes.c_short),
        ('Right', ctypes.c_short), ('Bottom', ctypes.c_short),
    ] if os.name == 'nt' else []


class _CONSOLE_SCREEN_BUFFER_INFO(_BaseStruct):
    _fields_ = [
        ('dwSize', _COORD),
        ('dwCursorPosition', _COORD),
        ('wAttributes', wintypes.WORD),
        ('srWindow', _SMALL_RECT),
        ('dwMaximumWindowSize', _COORD),
    ] if os.name == 'nt' else []


class _CONSOLE_CURSOR_INFO(_BaseStruct):
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('bVisible', wintypes.BOOL),
    ] if os.name == 'nt' else []


def _get_console_output_handle():
    if os.name != 'nt':
        return None
    _init_win_api()
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
    if not handle or handle == wintypes.HANDLE(-1).value:
        return None
    return handle


def _enable_windows_ansi():
    """直接透過 Win32 API 啟用 ANSI 並隱藏游標（完全不啟動 cmd.exe）。"""
    if os.name != 'nt':
        return
    ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
    try:
        kernel32 = ctypes.windll.kernel32
        out_handle = _get_console_output_handle()
        if not out_handle:
            return
        mode = wintypes.DWORD()
        if kernel32.GetConsoleMode(out_handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(out_handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)
        cursor_info = _CONSOLE_CURSOR_INFO(dwSize=1, bVisible=False)
        kernel32.SetConsoleCursorInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_CONSOLE_CURSOR_INFO)]
        kernel32.SetConsoleCursorInfo.restype = wintypes.BOOL
        kernel32.SetConsoleCursorInfo(out_handle, ctypes.byref(cursor_info))
    except Exception:
        pass


def _win_clear_console():
    """使用 Win32 API 徹底清除控制台畫面並把游標移回 (0, 0)，不啟動 cmd.exe 也不留殘影。"""
    try:
        kernel32 = ctypes.windll.kernel32
        out_handle = _get_console_output_handle()
        if not out_handle:
            return False
        csbi = _CONSOLE_SCREEN_BUFFER_INFO()
        kernel32.GetConsoleScreenBufferInfo.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_CONSOLE_SCREEN_BUFFER_INFO),
        ]
        kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
        kernel32.FillConsoleOutputCharacterW.argtypes = [
            wintypes.HANDLE, wintypes.WCHAR, wintypes.DWORD, _COORD, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.FillConsoleOutputCharacterW.restype = wintypes.BOOL
        kernel32.FillConsoleOutputAttribute.argtypes = [
            wintypes.HANDLE, wintypes.WORD, wintypes.DWORD, _COORD, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.FillConsoleOutputAttribute.restype = wintypes.BOOL
        kernel32.SetConsoleCursorPosition.argtypes = [wintypes.HANDLE, _COORD]
        kernel32.SetConsoleCursorPosition.restype = wintypes.BOOL

        if not kernel32.GetConsoleScreenBufferInfo(out_handle, ctypes.byref(csbi)):
            return False
        cells = csbi.dwSize.X * csbi.dwSize.Y
        origin = _COORD(0, 0)
        written = wintypes.DWORD()
        kernel32.FillConsoleOutputCharacterW(out_handle, ' ', cells, origin, ctypes.byref(written))
        kernel32.FillConsoleOutputAttribute(out_handle, csbi.wAttributes, cells, origin, ctypes.byref(written))
        kernel32.SetConsoleCursorPosition(out_handle, origin)
        return True
    except Exception:
        return False


def _win_cursor_home():
    try:
        kernel32 = ctypes.windll.kernel32
        out_handle = _get_console_output_handle()
        if not out_handle:
            return False
        kernel32.SetConsoleCursorPosition.argtypes = [wintypes.HANDLE, _COORD]
        kernel32.SetConsoleCursorPosition.restype = wintypes.BOOL
        return bool(kernel32.SetConsoleCursorPosition(out_handle, _COORD(0, 0)))
    except Exception:
        return False


def enable_terminal_mode():
    global _orig_term_settings
    if os.name == 'nt':
        # 直接以 Win32 API 啟用 ANSI 與停用快速編輯模式（完全不呼叫 cmd.exe）
        _enable_windows_ansi()
        _set_windows_quick_edit(enable=False)
    else:
        try:
            if sys.stdin.isatty():
                _orig_term_settings = termios.tcgetattr(sys.stdin.fileno())
                tty.setcbreak(sys.stdin.fileno())
        except Exception:
            _orig_term_settings = None


def restore_terminal_mode():
    if os.name == 'nt':
        _set_windows_quick_edit(enable=True)
    elif _orig_term_settings is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _orig_term_settings)
        except Exception:
            pass


def _poll_msvcrt_keys():
    """讀取 msvcrt 緩衝區中的有效按鍵（作為所有 Windows 終端機的可靠備援，並過濾輸入法暫存字元）。"""
    keys = []
    try:
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ('\x00', '\xe0'):
                if msvcrt.kbhit():
                    code = msvcrt.getwch()
                    mapped = {'H': 'w', 'P': 's', 'K': 'a', 'M': 'd'}.get(code)
                    if mapped:
                        keys.append(mapped)
            else:
                low = ch.lower()
                if low in KEY_TO_DIR or low in ('r', 'n', 'm'):
                    keys.append(low)
    except Exception:
        pass
    return keys


def read_key_nonblocking():
    """非阻塞讀取單一按鍵；Windows 併用 GetAsyncKeyState（繞過輸入法）與 msvcrt（相容所有終端機）。"""
    if os.name == 'nt':
        msvcrt_keys = _poll_msvcrt_keys()
        hw_keys = []
        if _is_console_focused():
            _init_win_api()
            user32 = ctypes.windll.user32
            for vk, ch in WIN_VK_MAP.items():
                pressed = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                was_pressed = _win_prev_vk_state[vk]
                _win_prev_vk_state[vk] = pressed
                if pressed and not was_pressed:
                    hw_keys.append(ch)
        else:
            for vk in _win_prev_vk_state:
                _win_prev_vk_state[vk] = False

        # 優先採用硬體鍵（避免輸入法攔截）；若硬體鍵未觸發則使用 msvcrt，避免同一次按鍵重複排入
        if hw_keys:
            _win_pending_keys.extend(hw_keys)
        elif msvcrt_keys:
            _win_pending_keys.extend(msvcrt_keys)

        if _win_pending_keys:
            return _win_pending_keys.popleft()
        return None
    else:
        try:
            dr, _, _ = select.select([sys.stdin], [], [], 0)
            if not dr:
                return None
            ch = sys.stdin.read(1)
            if ch == '\x1b':
                dr2, _, _ = select.select([sys.stdin], [], [], 0.005)
                if dr2:
                    ch2 = sys.stdin.read(1)
                    if ch2 == '[':
                        ch3 = sys.stdin.read(1)
                        return {'A': 'w', 'B': 's', 'D': 'a', 'C': 'd'}.get(ch3)
                return None
            return ch.lower()
        except Exception:
            return None


def clear_screen():
    if os.name == 'nt':
        if not _win_clear_console():
            sys.stdout.write('\033[2J\033[H')
            sys.stdout.flush()
        _set_windows_quick_edit(enable=False)
    else:
        sys.stdout.write('\033[2J\033[H')
        sys.stdout.flush()


def draw_frame(text):
    # 每行尾端清掉殘影（Windows 直接用 Win32 API 游標歸位，避免舊版 conhost ANSI 失效）
    if os.name == 'nt' and _win_cursor_home():
        lines = text.splitlines()
        padded = '\n'.join(line + '        ' for line in lines) + '\n'
        sys.stdout.write(padded)
        sys.stdout.flush()
    else:
        lines = text.splitlines()
        padded = '\n'.join(line + '\033[K' for line in lines) + '\n'
        sys.stdout.write('\033[H' + padded)
        sys.stdout.flush()


def safe_send(msg):
    if not running:
        return
    try:
        data = (msg + '\n').encode('utf-8')
        sock.sendall(data)
    except OSError:
        hard_exit()


def hard_exit():
    global running
    running = False
    restore_terminal_mode()
    try:
        sock.close()
    except OSError:
        pass
    os._exit(0)


def tcp_server():
    global saved_msg
    recv_buf = ''
    while running:
        try:
            data = sock.recv(BUFFER_SIZE)
            if data == b'':
                print('\n遠端已中斷連結，程式結束')
                hard_exit()
            recv_buf += data.decode('utf-8', errors='replace')
            while '\n' in recv_buf:
                line, recv_buf = recv_buf.split('\n', 1)
                line = line.strip()
                if not line:
                    continue
                parts = line.split('|')
                cmd = parts[0]

                if cmd == 'REJECT':
                    msg = parts[1] if len(parts) >= 2 else '拒絕連線'
                    print(f'\n[伺服器拒絕連線] {msg}')
                    hard_exit()

                elif cmd == 'STATE' and len(parts) >= 6:
                    with state_lock:
                        server_state['score'] = int(parts[1])
                        server_state['fruits'] = int(parts[2])
                        server_state['length'] = max(2, int(parts[3]))
                        server_state['dodges'] = max(0, int(parts[4]))
                        server_state['status'] = parts[5]
                        server_state['reason'] = parts[6] if len(parts) >= 7 else ''
                    state_ready.set()

                elif cmd == 'BOARD':
                    payload = line.split('|', 1)[1] if '|' in line else '[]'
                    try:
                        parsed = json.loads(payload)
                    except ValueError:
                        parsed = []
                    with state_lock:
                        board_data.clear()
                        board_data.extend(parsed)
                    board_ready.set()

                elif cmd == 'SAVED':
                    name = parts[1] if len(parts) >= 2 else ''
                    score = parts[2] if len(parts) >= 3 else '0'
                    saved_msg = f'已儲存成績：{name}（{score} 分）'
                    saved_ready.set()

        except (ConnectionAbortedError, ConnectionResetError, OSError):
            print('\n遠端已中斷連結，程式結束')
            hard_exit()


def get_phase_durations(dodges):
    """
    警告(三秒)與危險(一秒)持續時間，依據「躲過的跳殺數」縮短：
    - 0 ~ 15 次（約遊玩三分鐘）：平滑曲線縮短，於 15 次抵達 0.30s / 0.10s。
    - 15 ~ 25 次（再十次跳殺）：均量線性縮短至 0.15s / 0.05s。
    - 25 ~ 35 次（再十次跳殺）：均量線性縮短至 0.09s / 0.03s。
    - 35 次以上：固定維持下限 0.09s / 0.03s（另加上失敗前 0.10s 緩衝期）。
    """
    d = max(0, dodges)
    if d <= 15:
        t = d / 15.0
        scale = 0.10 + 0.90 * ((1.0 - t) ** 1.8)
    elif d <= 25:
        t2 = (d - 15.0) / 10.0
        scale = 0.10 - 0.05 * t2
    elif d <= 35:
        t3 = (d - 25.0) / 10.0
        scale = 0.05 - 0.02 * t3
    else:
        scale = 0.03
    warning_dur = round(3.0 * scale, 3)
    danger_dur = round(1.0 * scale, 3)
    return warning_dur, danger_dur


def build_board_text(snake, fruit, score, fruits_eaten, dodges, phase):
    """依目前狀態組合整面全形字元畫面。"""
    lines = []
    if phase == 'jumpscare_fail':
        for _ in range(BOARD_H):
            lines.append(CHAR_BANG * BOARD_W)
        return '\n'.join(lines) + '\n'

    snake_head = snake[0]
    snake_body = set(snake[1:])

    if phase == 'warning':
        wall_ch = CHAR_BANG
        fruit_ch = CHAR_FRUIT
        head_ch = CHAR_HEAD
        body_ch = CHAR_BODY
        empty_ch = CHAR_EMPTY
    elif phase == 'danger':
        wall_ch = CHAR_BANG
        fruit_ch = CHAR_BANG
        head_ch = CHAR_BANG
        body_ch = CHAR_BANG
        empty_ch = CHAR_EMPTY
    else:
        wall_ch = CHAR_WALL
        fruit_ch = CHAR_FRUIT
        head_ch = CHAR_HEAD
        body_ch = CHAR_BODY
        empty_ch = CHAR_EMPTY

    for y in range(BOARD_H):
        row = []
        for x in range(BOARD_W):
            if x == 0 or x == BOARD_W - 1 or y == 0 or y == BOARD_H - 1:
                row.append(wall_ch)
            elif (x, y) == snake_head:
                row.append(head_ch)
            elif (x, y) in snake_body:
                row.append(body_ch)
            elif (x, y) == fruit:
                row.append(fruit_ch)
            else:
                row.append(empty_ch)
        lines.append(''.join(row))

    warn_d, dang_d = get_phase_durations(dodges)
    lines.append(
        f'分數：{score}　吃果：{fruits_eaten}　長度：{len(snake)}　躲過：{dodges}　'
        f'移動：WASD / IJKL　(預警:{warn_d:.2f}s / 危險:{dang_d:.2f}s)'
    )
    if phase == 'warning':
        lines.append('【WARNING】牆壁異常！')
    elif phase == 'danger':
        lines.append('【DANGER】快關掉視窗！')
    else:
        lines.append('　')
    return '\n'.join(lines) + '\n'


def render_fail_screen(score, fruits_eaten, length, reason, notice=''):
    clear_screen()
    if reason == 'jumpscare':
        for _ in range(BOARD_H):
            sys.stdout.write(CHAR_BANG * BOARD_W + '\n')
        sys.stdout.write('\n')
        sys.stdout.write(f'遊戲失敗（跳殺）！　最終分數：{score}　吃果：{fruits_eaten}　長度：{length}\n')
        sys.stdout.write(HINT_TEXT + '\n')
    else:
        reason_text = '撞牆' if reason == 'wall' else '撞到自己'
        for _ in range(BOARD_H):
            sys.stdout.write(CHAR_BANG * BOARD_W + '\n')
        sys.stdout.write('\n')
        sys.stdout.write(f'遊戲結束（{reason_text}）！　最終分數：{score}　吃果：{fruits_eaten}　長度：{length}\n')
    if notice:
        sys.stdout.write(f'{notice}\n')
    sys.stdout.write('\n按 R 開新遊戲　｜　按 N 輸入名稱儲存成績　｜　按 M 查看排行榜\n')
    sys.stdout.flush()


def spawn_fruit(snake):
    occupied = set(snake)
    candidates = [
        (x, y)
        for x in range(1, BOARD_W - 1)
        for y in range(1, BOARD_H - 1)
        if (x, y) not in occupied
    ]
    if not candidates:
        return (1, 1)
    return random.choice(candidates)


def init_snake(target_length):
    cx, cy = BOARD_W // 2, BOARD_H // 2
    snake = [(cx, cy)]
    # 往左展開初始身體，確保在棋盤內
    for i in range(1, max(2, target_length)):
        nx = cx - i
        if nx >= 1:
            snake.append((nx, cy))
        else:
            snake.append((1, min(BOARD_H - 2, cy + (1 - nx))))
    return snake


def enqueue_direction(input_queue, current_dir, new_dir):
    """
    預輸入佇列（Input Buffering）：
    最多快取 2 步轉向，並以最後排入的方向做反向防呆與去重。
    """
    if len(input_queue) >= 2:
        return
    ref_dir = input_queue[-1] if input_queue else current_dir
    if new_dir == ref_dir:
        return
    if new_dir == OPPOSITE[ref_dir]:
        return
    input_queue.append(new_dir)


def show_leaderboard_screen():
    board_ready.clear()
    safe_send('BOARD')
    board_ready.wait(timeout=2.0)

    clear_screen()
    sys.stdout.write('========== 排行榜（前 10 名）==========\n')
    with state_lock:
        rows = list(board_data)
    if not rows:
        sys.stdout.write('目前尚無任何紀錄。\n')
    else:
        for idx, item in enumerate(rows, start=1):
            name = item.get('name', '無名玩家')
            score = item.get('score', 0)
            fruits = item.get('fruits', 0)
            length = item.get('length', 0)
            sys.stdout.write(f'{idx:>2}. {name:<12} 分數：{score:<5} 吃果：{fruits:<4} 長度：{length}\n')
    sys.stdout.write('=======================================\n')
    sys.stdout.write('按任意鍵返回失敗畫面...\n')
    sys.stdout.flush()

    while running:
        if read_key_nonblocking() is not None:
            break
        time.sleep(0.03)


def prompt_save_name():
    restore_terminal_mode()
    flush_stdin_buffer()
    try:
        sys.stdout.write('\n請輸入要儲存到排行榜的名稱（直接 Enter 取消）：')
        sys.stdout.flush()
        name = sys.stdin.readline().strip()
    except (EOFError, KeyboardInterrupt):
        hard_exit()
    finally:
        enable_terminal_mode()

    if not name:
        return '已取消儲存。'

    saved_ready.clear()
    safe_send(f'SAVE|{name.replace("|", "")}')
    if saved_ready.wait(timeout=2.0):
        return saved_msg
    return '儲存訊息已送出。'


def fail_screen_loop(score, fruits_eaten, length, reason, already_sent_fail=False):
    # 必須先完整渲染出失敗畫面，才發送 fail 訊號給 sv
    render_fail_screen(score, fruits_eaten, length, reason)
    if not already_sent_fail and running:
        safe_send(f'FAIL|{reason}')

    notice = ''
    while running:
        key = read_key_nonblocking()
        if key == 'r':
            state_ready.clear()
            safe_send('RESET')
            state_ready.wait(timeout=2.0)
            return 'restart'
        elif key == 'n':
            notice = prompt_save_name()
            render_fail_screen(score, fruits_eaten, length, reason, notice=notice)
        elif key == 'm':
            show_leaderboard_screen()
            render_fail_screen(score, fruits_eaten, length, reason, notice=notice)
        time.sleep(0.03)
    return 'exit'


def run_game_round(initial_score, initial_fruits, initial_length, initial_dodges):
    score = initial_score
    fruits_eaten = initial_fruits
    dodges = max(0, initial_dodges)
    target_length = max(2, initial_length)
    snake = init_snake(target_length)
    fruit = spawn_fruit(snake)

    direction = 'RIGHT'
    input_queue = deque()  # 預輸入佇列，最多快取 2 步

    phase = 'normal'
    warn_sent = False
    danger_sent = False
    round_start = time.monotonic()
    normal_duration = random.uniform(7.0, 12.0)
    warn_start = None
    danger_start = None

    next_tick = time.monotonic()
    clear_screen()

    while running:
        # 持續讀取按鍵並放入 input_queue
        while True:
            key = read_key_nonblocking()
            if key is None:
                break
            if key in KEY_TO_DIR:
                enqueue_direction(input_queue, direction, KEY_TO_DIR[key])

        now = time.monotonic()
        warn_dur, danger_dur = get_phase_durations(dodges)

        # 跳殺階段切換：normal -> warning -> danger -> (0.1s緩衝) -> jumpscare fail
        if phase == 'normal':
            if now - round_start >= normal_duration:
                phase = 'warning'
                warn_start = now
                if not warn_sent:
                    warn_sent = True
                    safe_send('WARN')
        elif phase == 'warning':
            if now - warn_start >= warn_dur:
                phase = 'danger'
                danger_start = now
                if not danger_sent:
                    danger_sent = True
                    safe_send('DANGER')
        elif phase == 'danger':
            if now - danger_start >= danger_dur:
                # 進入 0.1 秒緩衝期，讓玩家在最後一刻關視窗仍來得及
                deadline = time.monotonic() + FAIL_BUFFER_SECONDS
                while running and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not running:
                    return None
                # 先渲染整個方框都是！的失敗畫面，再交由 fail_screen_loop 發送 FAIL
                draw_frame(build_board_text(snake, fruit, score, fruits_eaten, dodges, 'jumpscare_fail'))
                return (score, fruits_eaten, len(snake), 'jumpscare')

        # 依固定節奏移動蛇
        if now >= next_tick:
            next_tick = now + TICK_INTERVAL
            if input_queue:
                direction = input_queue.popleft()

            dx, dy = DIR_DELTA[direction]
            hx, hy = snake[0]
            nhx, nhy = hx + dx, hy + dy

            # 撞牆判定
            fail_reason = None
            if nhx <= 0 or nhx >= BOARD_W - 1 or nhy <= 0 or nhy >= BOARD_H - 1:
                fail_reason = 'wall'
            else:
                # 若這步沒吃到果子，尾巴會縮短，因此允許走到尾巴原本那格
                will_eat = (nhx, nhy) == fruit
                body_to_check = snake if will_eat else snake[:-1]
                if (nhx, nhy) in body_to_check:
                    fail_reason = 'self'

            if fail_reason is not None:
                # 0.1 秒緩衝期
                deadline = time.monotonic() + FAIL_BUFFER_SECONDS
                while running and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not running:
                    return None
                draw_frame(build_board_text(snake, fruit, score, fruits_eaten, dodges, 'jumpscare_fail'))
                return (score, fruits_eaten, len(snake), fail_reason)

            snake.insert(0, (nhx, nhy))
            if (nhx, nhy) == fruit:
                score += 3
                fruits_eaten += 1
                fruit = spawn_fruit(snake)
                # 通知 sv 更新吃過的果和身體長度（sv 同時分數 +1）
                safe_send(f'EAT|{fruits_eaten}|{len(snake)}')
            else:
                snake.pop()

            draw_frame(build_board_text(snake, fruit, score, fruits_eaten, dodges, phase))

        time.sleep(0.01)

    return None


def tcp_client():
    """遊戲主迴圈（比照參考程式的 tcp_client 執行緒風格）。"""
    safe_send(f'JOIN|{PLAYER_ID}')
    if not state_ready.wait(timeout=5.0):
        print('無法取得伺服器狀態，程式結束')
        hard_exit()

    enable_terminal_mode()
    try:
        while running:
            with state_lock:
                score = server_state['score']
                fruits = server_state['fruits']
                length = server_state['length']
                dodges = server_state['dodges']
                status = server_state['status']
                reason = server_state['reason'] or 'wall'

            if status == 'fail':
                action = fail_screen_loop(score, fruits, length, reason, already_sent_fail=True)
                if action != 'restart':
                    break
                continue

            result = run_game_round(score, fruits, length, dodges)
            if result is None or not running:
                break
            f_score, f_fruits, f_len, f_reason = result
            with state_lock:
                server_state['score'] = f_score
                server_state['fruits'] = f_fruits
                server_state['length'] = f_len
                server_state['status'] = 'fail'
                server_state['reason'] = f_reason

            action = fail_screen_loop(f_score, f_fruits, f_len, f_reason, already_sent_fail=False)
            if action != 'restart':
                break
    except KeyboardInterrupt:
        hard_exit()
    finally:
        restore_terminal_mode()


def main():
    if os.name == 'nt':
        _set_windows_quick_edit(enable=False)
    try:
        sock.connect(remote_addr)
    except OSError as e:
        print(f'無法連線到伺服器 {remote_addr}: {e}')
        sys.exit(1)

    thread_server = threading.Thread(target=tcp_server, daemon=True)
    thread_client = threading.Thread(target=tcp_client, daemon=True)
    thread_server.start()
    thread_client.start()

    try:
        thread_client.join()
    except KeyboardInterrupt:
        hard_exit()
    finally:
        hard_exit()


if __name__ == '__main__':
    main()