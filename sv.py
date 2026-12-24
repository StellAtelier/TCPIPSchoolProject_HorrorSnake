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
socket = _ensure_package('socket')
threading = _ensure_package('threading')
json = _ensure_package('json')
os = _ensure_package('os')

BUFFER_SIZE = 4096
bind_ip = '0.0.0.0'
bind_port = 6000
LEADERBOARD_FILE = 'leaderboard.json'

DEFAULT_SCORE = 0
DEFAULT_FRUITS = 0
DEFAULT_LENGTH = 3  # 初始蛇身長度（含蛇頭）
DEFAULT_DODGES = 0  # 初始躲過跳殺次數

lock = threading.Lock()
# 依 player_id 記錄玩家資料：{ player_id: {'ip': str, 'score': int, 'fruits': int, 'length': int, 'dodges': int, 'status': str, 'reason': str} }
client_records = {}
# 目前正在連線中的 player_id：{ player_id: sock }
active_clients = {}
leaderboard = []


def load_leaderboard():
    global leaderboard
    if os.path.exists(LEADERBOARD_FILE):
        try:
            with open(LEADERBOARD_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    leaderboard = data
        except (OSError, ValueError):
            leaderboard = []


def save_leaderboard():
    try:
        with open(LEADERBOARD_FILE, 'w', encoding='utf-8') as f:
            json.dump(leaderboard, f, ensure_ascii=False, indent=2)
    except OSError as e:
        print(f'排行榜存檔失敗: {e}')


def get_or_create_record(player_id, ip=''):
    if player_id not in client_records:
        client_records[player_id] = {
            'ip': ip,
            'score': DEFAULT_SCORE,
            'fruits': DEFAULT_FRUITS,
            'length': DEFAULT_LENGTH,
            'dodges': DEFAULT_DODGES,
            'status': 'normal',
            'reason': '',
        }
    elif ip:
        client_records[player_id]['ip'] = ip
    return client_records[player_id]


def send_line(sock, text):
    data = (text + '\n').encode('utf-8')
    sock.sendall(data)


def build_state_msg(rec):
    return (
        f"STATE|{rec['score']}|{rec['fruits']}|{rec['length']}|{rec.get('dodges', 0)}"
        f"|{rec['status']}|{rec['reason']}"
    )


def format_board_payload():
    top = sorted(
        leaderboard,
        key=lambda item: (item.get('score', 0), item.get('fruits', 0)),
        reverse=True,
    )[:10]
    return json.dumps(top, ensure_ascii=False)


def handle_disconnect(player_id, new_sock, sockname):
    if player_id is not None:
        with lock:
            if active_clients.get(player_id) is new_sock:
                del active_clients[player_id]
            rec = get_or_create_record(player_id, sockname[0])
            status = rec['status']
            if status == 'normal':
                rec['score'] -= 10
                rec['length'] += 1
                print(f'[斷線結算] {player_id} ({sockname[0]}) 無警告斷線：分數 -10、身體 +1 -> {rec}')
            elif status == 'warning':
                rec['score'] += 3
                rec['dodges'] = rec.get('dodges', 0) + 1
                rec['status'] = 'normal'
                rec['reason'] = ''
                print(f'[斷線結算] {player_id} ({sockname[0]}) 警告期斷線：分數 +3、躲過 +1 -> {rec}')
            elif status == 'danger':
                rec['score'] += 5
                rec['length'] = max(2, rec['length'] - 1)
                rec['dodges'] = rec.get('dodges', 0) + 1
                rec['status'] = 'normal'
                rec['reason'] = ''
                print(f'[斷線結算] {player_id} ({sockname[0]}) 危險期斷線：分數 +5、身體 -1、躲過 +1 -> {rec}')
            elif status == 'fail':
                print(f'[斷線結算] {player_id} ({sockname[0]}) 維持失敗畫面 -> {rec}')
    print('Remote {} disconnected, close the socket.'.format(sockname))
    try:
        new_sock.close()
    except OSError:
        pass


def process_message(player_id, ip, new_sock, text):
    """處理單一訊息；回傳 (registered_player_id, keep_alive)。"""
    parts = text.split('|')
    cmd = parts[0].strip()

    with lock:
        if cmd == 'JOIN':
            pid = parts[1].strip() if len(parts) >= 2 and parts[1].strip() else f'ip_{ip}'
            if pid in active_clients and active_clients[pid] is not new_sock:
                print(f'[拒絕連線] 玩家 ID {pid} ({ip}) 已經有連線中的 ct')
                try:
                    send_line(new_sock, f'REJECT|玩家 ID {pid} 已經有一個連線中的 ct，拒絕重複連線。')
                except OSError:
                    pass
                return (None, False)
            active_clients[pid] = new_sock
            rec = get_or_create_record(pid, ip)
            resp = build_state_msg(rec)
            print(f'[連線] {pid} ({ip}) 加入，回傳狀態：{resp}')
            send_line(new_sock, resp)
            return (pid, True)

        if player_id is None:
            return (None, True)

        rec = get_or_create_record(player_id, ip)

        if cmd == 'EAT':
            # 只更新吃過的果和身體長度（分數依規則 +3）
            if len(parts) >= 3:
                try:
                    new_fruits = int(parts[1])
                    new_length = int(parts[2])
                    rec['score'] += 3
                    rec['fruits'] = new_fruits
                    rec['length'] = max(2, new_length)
                    print(f'[吃果] {player_id} ({ip}) score={rec["score"]} fruits={rec["fruits"]} length={rec["length"]}')
                except ValueError:
                    pass

        elif cmd == 'WARN':
            rec['status'] = 'warning'
            rec['reason'] = ''
            print(f'[警告] {player_id} ({ip}) 進入 warning 期')

        elif cmd == 'DANGER':
            rec['status'] = 'danger'
            rec['reason'] = ''
            print(f'[危險] {player_id} ({ip}) 進入 danger 期')

        elif cmd == 'FAIL':
            reason = parts[1].strip() if len(parts) >= 2 else 'wall'
            rec['status'] = 'fail'
            rec['reason'] = reason
            print(f'[失敗] {player_id} ({ip}) 遊戲失敗 ({reason}) -> {rec}')

        elif cmd == 'RESET':
            rec['score'] = DEFAULT_SCORE
            rec['fruits'] = DEFAULT_FRUITS
            rec['length'] = DEFAULT_LENGTH
            rec['dodges'] = DEFAULT_DODGES
            rec['status'] = 'normal'
            rec['reason'] = ''
            resp = build_state_msg(rec)
            print(f'[重開] {player_id} ({ip}) 重新開始遊戲 -> {resp}')
            send_line(new_sock, resp)

        elif cmd == 'SAVE':
            name = parts[1].strip() if len(parts) >= 2 else '無名玩家'
            if not name:
                name = '無名玩家'
            entry = {
                'name': name[:20],
                'player_id': player_id,
                'ip': ip,
                'score': rec['score'],
                'fruits': rec['fruits'],
                'length': rec['length'],
                'dodges': rec.get('dodges', 0),
            }
            leaderboard.append(entry)
            save_leaderboard()
            print(f'[排行榜] {player_id} ({ip}) 儲存成績：{entry}')
            send_line(new_sock, f'SAVED|{entry["name"]}|{entry["score"]}')

        elif cmd == 'BOARD':
            payload = format_board_payload()
            send_line(new_sock, f'BOARD|{payload}')

    return (player_id, True)


def connection_thread(new_sock, sockname):
    ip = sockname[0]
    player_id = None
    recv_buf = ''
    try:
        while True:
            data = new_sock.recv(BUFFER_SIZE)
            if data == b'':
                handle_disconnect(player_id, new_sock, sockname)
                break
            recv_buf += data.decode('utf-8', errors='replace')
            keep_alive = True
            while '\n' in recv_buf:
                line, recv_buf = recv_buf.split('\n', 1)
                line = line.strip()
                if line:
                    print('The client at {} says {!r}'.format(sockname, line))
                    player_id, keep_alive = process_message(player_id, ip, new_sock, line)
                    if not keep_alive:
                        break
            if not keep_alive:
                try:
                    new_sock.close()
                except OSError:
                    pass
                break
    except (ConnectionAbortedError, ConnectionResetError, OSError):
        handle_disconnect(player_id, new_sock, sockname)


def main():
    load_leaderboard()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind_ip, bind_port))
    sock.listen(5)
    print('Listening at {}'.format(sock.getsockname()))

    while True:
        print('Waiting to accept a new connection')
        new_sock, sockname = sock.accept()
        ip = sockname[0]
        print('We have accepted a connection from', sockname)
        print(' Socket name:', new_sock.getsockname())
        print(' Socket peer:', new_sock.getpeername())

        # 改於收到 JOIN|{player_id} 後再檢查是否重複連線，以支援共享 IP 多人遊玩

        thread_client = threading.Thread(
            target=connection_thread,
            args=(new_sock, sockname),
            daemon=True,
        )
        thread_client.start()


if __name__ == '__main__':
    main()