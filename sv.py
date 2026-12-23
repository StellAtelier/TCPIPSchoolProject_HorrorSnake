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
bind_ip = '127.0.0.1'
bind_port = 6000
LEADERBOARD_FILE = 'leaderboard.json'

DEFAULT_SCORE = 0
DEFAULT_FRUITS = 0
DEFAULT_LENGTH = 3  # 初始蛇身長度（含蛇頭）
DEFAULT_DODGES = 0  # 初始躲過跳殺次數

lock = threading.Lock()
# 依 IP 記錄玩家資料：{ ip: {'score': int, 'fruits': int, 'length': int, 'status': str, 'reason': str} }
client_records = {}
# 目前正在連線中的 IP：{ ip: sock }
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


def get_or_create_record(ip):
    if ip not in client_records:
        client_records[ip] = {
            'score': DEFAULT_SCORE,
            'fruits': DEFAULT_FRUITS,
            'length': DEFAULT_LENGTH,
            'dodges': DEFAULT_DODGES,
            'status': 'normal',
            'reason': '',
        }
    return client_records[ip]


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


def handle_disconnect(ip, new_sock, sockname):
    with lock:
        if active_clients.get(ip) is new_sock:
            del active_clients[ip]
        rec = get_or_create_record(ip)
        status = rec['status']
        if status == 'normal':
            rec['score'] -= 10
            rec['length'] += 1
            print(f'[斷線結算] {ip} 無警告斷線：分數 -10、身體 +1 -> {rec}')
        elif status == 'warning':
            rec['score'] += 3
            rec['dodges'] = rec.get('dodges', 0) + 1
            rec['status'] = 'normal'
            rec['reason'] = ''
            print(f'[斷線結算] {ip} 警告期斷線：分數 +3、躲過 +1 -> {rec}')
        elif status == 'danger':
            rec['score'] += 5
            rec['length'] = max(2, rec['length'] - 2)
            rec['dodges'] = rec.get('dodges', 0) + 1
            rec['status'] = 'normal'
            rec['reason'] = ''
            print(f'[斷線結算] {ip} 危險期斷線：分數 +5、身體 -2、躲過 +1 -> {rec}')
        elif status == 'fail':
            print(f'[斷線結算] {ip} 維持失敗畫面 -> {rec}')
    print('Remote {} disconnected, close the socket.'.format(sockname))
    try:
        new_sock.close()
    except OSError:
        pass


def process_message(ip, new_sock, text):
    parts = text.split('|')
    cmd = parts[0].strip()

    with lock:
        rec = get_or_create_record(ip)

        if cmd == 'JOIN':
            resp = build_state_msg(rec)
            print(f'[連線] {ip} 加入，回傳狀態：{resp}')
            send_line(new_sock, resp)

        elif cmd == 'EAT':
            # 只更新吃過的果和身體長度（分數依規則 +3）
            if len(parts) >= 3:
                try:
                    new_fruits = int(parts[1])
                    new_length = int(parts[2])
                    rec['score'] += 3
                    rec['fruits'] = new_fruits
                    rec['length'] = max(2, new_length)
                    print(f'[吃果] {ip} score={rec["score"]} fruits={rec["fruits"]} length={rec["length"]}')
                except ValueError:
                    pass

        elif cmd == 'WARN':
            rec['status'] = 'warning'
            rec['reason'] = ''
            print(f'[警告] {ip} 進入 warning 期')

        elif cmd == 'DANGER':
            rec['status'] = 'danger'
            rec['reason'] = ''
            print(f'[危險] {ip} 進入 danger 期')

        elif cmd == 'FAIL':
            reason = parts[1].strip() if len(parts) >= 2 else 'wall'
            rec['status'] = 'fail'
            rec['reason'] = reason
            print(f'[失敗] {ip} 遊戲失敗 ({reason}) -> {rec}')

        elif cmd == 'RESET':
            rec['score'] = DEFAULT_SCORE
            rec['fruits'] = DEFAULT_FRUITS
            rec['length'] = DEFAULT_LENGTH
            rec['dodges'] = DEFAULT_DODGES
            rec['status'] = 'normal'
            rec['reason'] = ''
            resp = build_state_msg(rec)
            print(f'[重開] {ip} 重新開始遊戲 -> {resp}')
            send_line(new_sock, resp)

        elif cmd == 'SAVE':
            name = parts[1].strip() if len(parts) >= 2 else '無名玩家'
            if not name:
                name = '無名玩家'
            entry = {
                'name': name[:20],
                'ip': ip,
                'score': rec['score'],
                'fruits': rec['fruits'],
                'length': rec['length'],
                'dodges': rec.get('dodges', 0),
            }
            leaderboard.append(entry)
            save_leaderboard()
            print(f'[排行榜] {ip} 儲存成績：{entry}')
            send_line(new_sock, f'SAVED|{entry["name"]}|{entry["score"]}')

        elif cmd == 'BOARD':
            payload = format_board_payload()
            send_line(new_sock, f'BOARD|{payload}')


def connection_thread(new_sock, sockname):
    ip = sockname[0]
    recv_buf = ''
    try:
        while True:
            data = new_sock.recv(BUFFER_SIZE)
            if data == b'':
                handle_disconnect(ip, new_sock, sockname)
                break
            recv_buf += data.decode('utf-8', errors='replace')
            while '\n' in recv_buf:
                line, recv_buf = recv_buf.split('\n', 1)
                line = line.strip()
                if line:
                    print('The client at {} says {!r}'.format(sockname, line))
                    process_message(ip, new_sock, line)
    except (ConnectionAbortedError, ConnectionResetError, OSError):
        handle_disconnect(ip, new_sock, sockname)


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

        with lock:
            if ip in active_clients:
                print(f'[拒絕連線] IP {ip} 已經有連線中的 ct')
                try:
                    send_line(new_sock, 'REJECT|此 IP 已經有一個連線中的 ct，拒絕重複連線。')
                except OSError:
                    pass
                try:
                    new_sock.close()
                except OSError:
                    pass
                continue
            active_clients[ip] = new_sock

        thread_client = threading.Thread(
            target=connection_thread,
            args=(new_sock, sockname),
            daemon=True,
        )
        thread_client.start()


if __name__ == '__main__':
    main()
