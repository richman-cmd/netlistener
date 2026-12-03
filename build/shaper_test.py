"""
Hız sınırlayıcıyı gerçek WinDivert sürücüsüyle sınar (yalnızca Windows, yönetici).

Bilgisayarın kendi içinde (127.0.0.1) bir TCP akışı açar ve paketleri NetListener'ın
sınırlayıcısından geçirir:
  1. Sınırlayıcı kapalı: makinenin ham hızı
  2. Sınırlayıcı açık ama bu program sınırsız: paketlerin Python'dan geçerken ulaşabildiği
     en yüksek hız (sınırlayıcının kapasitesi)
  3. Bu programa 100 / 50 / 10 Mbps sınır: ölçülen hız sınıra ne kadar yakın

GitHub Actions bu betiği her derlemede çalıştırır.
"""

import os
import socket
import sys
import threading
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import netlistener as nl  # noqa: E402

SECS = 6.0
CHUNK = b"x" * 65536


def listener():
    """Windows'un seçtiği boş bir portta dinleyen soket (sabit port ayrılmış olabilir)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    return srv, srv.getsockname()[1]


def stream_rate(srv, secs=SECS):
    """srv'ye secs saniye veri gönderir; son (secs-2) saniyenin hızı (Mbps)."""
    port = srv.getsockname()[1]
    received = []

    def server():
        c, _ = srv.accept()
        total = 0
        while True:
            d = c.recv(1 << 20)
            if not d:
                break
            total += len(d)
            received.append((time.perf_counter(), total))
        c.close()

    th = threading.Thread(target=server, daemon=True)
    th.start()
    cli = socket.create_connection(("127.0.0.1", port))
    end = time.perf_counter() + secs
    try:
        while time.perf_counter() < end:
            cli.sendall(CHUNK)
    finally:
        cli.close()
        th.join(10)
        srv.close()
    t0 = received[0][0] + 2.0
    pts = [(t, b) for t, b in received if t >= t0]
    if len(pts) < 2:
        return 0.0
    return (pts[-1][1] - pts[0][1]) * 8 / (pts[-1][0] - pts[0][0]) / 1e6


def with_shaper(limit_bits):
    srv, port = listener()
    cm = nl.ConnectionMap()
    sh = nl.Shaper(cm)
    sh.save = lambda: None
    # Yalnızca test portunun loopback trafiğini yakala (gerçek programda !loopback).
    sh.FILTER = f"loopback and tcp and (tcp.SrcPort == {port} or tcp.DstPort == {port})"
    me = nl.process_name(os.getpid()).lower()
    # Bağlantı açılır açılmaz portu bu programa eşleyebilmek için eşlemeyi sık yenile.
    stop = threading.Event()

    def refresher():
        while not stop.is_set():
            cm.refresh()
            time.sleep(0.05)

    threading.Thread(target=refresher, daemon=True).start()
    if limit_bits:
        sh.set(f"app:{me}", None, limit_bits)          # loopback'te paketler "giden" görünür
    else:
        sh.set("app:baska-bir-program.exe", 1_000_000, None)  # sınırlayıcı açık, bu program sınırsız
    if sh.error or not sh.handle:
        raise SystemExit(f"WinDivert açılamadı: {sh.error}")
    try:
        return stream_rate(srv), sh.dropped
    finally:
        stop.set()
        sh.stop()


def main():
    if os.name != "nt":
        sys.exit("Bu test Windows'ta çalışır.")
    if nl.pydivert is None:
        sys.exit("pydivert yüklü değil")
    ok = True
    raw = stream_rate(listener()[0])
    print(f"1) Sınırlayıcı kapalı (ham loopback):           {raw:9.1f} Mbps")
    cap, dropped = with_shaper(None)
    print(f"2) Sınırlayıcıdan geçerek, sınırsız (kapasite): {cap:9.1f} Mbps  (düşen paket {dropped})")
    if cap < 150:
        print("   HATA: sınırlayıcı 150 Mbps'yi bile taşıyamıyor")
        ok = False
    for mbps in (100, 50, 10):
        got, dropped = with_shaper(mbps * 1_000_000)
        err = (got - mbps) / mbps * 100
        good = abs(err) <= 10
        ok = ok and good
        print(f"3) Sınır {mbps:3} Mbps -> ölçülen {got:7.1f} Mbps  (sapma {err:+5.1f}%)  "
              f"{'TAMAM' if good else 'HATA'}  (düşen paket {dropped})")
    print("SONUÇ:", "BAŞARILI" if ok else "BAŞARISIZ")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    with mock.patch.object(nl.Shaper, "save", lambda self: None):
        main()
