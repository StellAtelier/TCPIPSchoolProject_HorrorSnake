# -*- coding: utf-8 -*-
import sys
import subprocess


def _ensure_package(import_name, pip_name=None):
    try:
        return __import__(import_name)
    except ImportError:
        pkg = pip_name or import_name
        print(f'找不到套件 {pkg}，正在嘗試安裝...')
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', pkg])
        return __import__(import_name)


# 確認所有套件都可用（若為缺少之第三方套件會自動安裝）
threading = _ensure_package('threading')
socket = _ensure_package('socket')
os = _ensure_package('os')
time = _ensure_package('time')
random = _ensure_package('random')
json = _ensure_package('json')
collections = _ensure_package('collections')
deque = collections.deque

if os.name == 'nt':
    msvcrt = _ensure_package('msvcrt')
else:
    termios = _ensure_package('termios')
    tty = _ensure_package('tty')
    select = _ensure_package('select')

BUFFER_SIZE = 4096
remote_addr = ('127.0.0.1', 6000)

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
    'w': 'UP', 'i': 'UP',
    's': 'DOWN', 'k': 'DOWN',
    'a': 'LEFT', 'j': 'LEFT',
    'd': 'RIGHT', 'l': 'RIGHT',
}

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
    'status': 'normal',
    'reason': '',
}
board_data = []
saved_msg = ''

# POSIX 終端機原始設定
_orig_term_settings = None


def enable_terminal_mode():
    global _orig_term_settings
    if os.name == 'nt':
        # 啟用 Windows ANSI 跳脫序列以減少閃爍
        os.system('')
    else:
        try:
            if sys.stdin.isatty():
                _orig_term_settings = termios.tcgetattr(sys.stdin.fileno())
                tty.setcbreak(sys.stdin.fileno())
        except Exception:
            _orig_term_settings = None


def restore_terminal_mode():
    if os.name != 'nt' and _orig_term_settings is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _orig_term_settings)
        except Exception:
            pass


def read_key_nonblocking():
    """非阻塞讀取單一按鍵；若無按鍵則回傳 None。"""
    if os.name == 'nt':
        if not msvcrt.kbhit():
            return None
        ch = msvcrt.getwch()
        if ch in ('\x00', '\xe0'):
            if msvcrt.kbhit():
                code = msvcrt.getwch()
                return {'H': 'w', 'P': 's', 'K': 'a', 'M': 'd'}.get(code)
            return None
        return ch.lower()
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
        os.system('cls')
    else:
        sys.stdout.write('\033[2J\033[H')
        sys.stdout.flush()


def draw_frame(text):
    sys.stdout.write('\033[H' + text)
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
    """接收 sv 封包（比照參考程式的 tcp_server 執行緒風格）。"""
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

                elif cmd == 'STATE' and len(parts) >= 5:
                    with state_lock:
                        server_state['score'] = int(parts[1])
                        server_state['fruits'] = int(parts[2])
                        server_state['length'] = max(2, int(parts[3]))
                        server_state['status'] = parts[4]
                        server_state['reason'] = parts[5] if len(parts) >= 6 else ''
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


def get_phase_durations(fruits_eaten):
    """
    警告(三秒)與危險(一秒)持續時間：
    只會根據吃過的果子數量慢慢縮短。
    約在吃 25~30 顆果子（遊戲開始約兩分鐘）後縮短到需要快速反應才能及時關視窗。
    """
    scale = max(0.20, 1.0 - fruits_eaten * 0.025)
    warning_dur = round(3.0 * scale, 3)
    danger_dur = round(1.0 * scale, 3)
    return warning_dur, danger_dur


def build_board_text(snake, fruit, score, fruits_eaten, phase):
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

    warn_d, dang_d = get_phase_durations(fruits_eaten)
    lines.append(
        f'分數：{score}　吃果：{fruits_eaten}　長度：{len(snake)}　'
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


def run_game_round(initial_score, initial_fruits, initial_length):
    score = initial_score
    fruits_eaten = initial_fruits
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
        warn_dur, danger_dur = get_phase_durations(fruits_eaten)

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
                draw_frame(build_board_text(snake, fruit, score, fruits_eaten, 'jumpscare_fail'))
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
                draw_frame(build_board_text(snake, fruit, score, fruits_eaten, 'jumpscare_fail'))
                return (score, fruits_eaten, len(snake), fail_reason)

            snake.insert(0, (nhx, nhy))
            if (nhx, nhy) == fruit:
                score += 1
                fruits_eaten += 1
                fruit = spawn_fruit(snake)
                # 通知 sv 更新吃過的果和身體長度（sv 同時分數 +1）
                safe_send(f'EAT|{fruits_eaten}|{len(snake)}')
            else:
                snake.pop()

            draw_frame(build_board_text(snake, fruit, score, fruits_eaten, phase))

        time.sleep(0.01)

    return None


def tcp_client():
    """遊戲主迴圈（比照參考程式的 tcp_client 執行緒風格）。"""
    safe_send('JOIN')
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
                status = server_state['status']
                reason = server_state['reason'] or 'wall'

            if status == 'fail':
                action = fail_screen_loop(score, fruits, length, reason, already_sent_fail=True)
                if action != 'restart':
                    break
                continue

            result = run_game_round(score, fruits, length)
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