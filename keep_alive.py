"""
Keep Alive server — supaya Replit tidak sleep
UptimeRobot akan ping endpoint ini setiap 5 menit
"""
from flask import Flask
from threading import Thread
import datetime

app = Flask("")

start_time = datetime.datetime.now()

@app.route("/")
def home():
    uptime = datetime.datetime.now() - start_time
    hours  = int(uptime.total_seconds() // 3600)
    mins   = int((uptime.total_seconds() % 3600) // 60)
    return (
        f"<h2>✅ ICT Bot AKTIF</h2>"
        f"<p>Pair : XAU/USD M5</p>"
        f"<p>Uptime : {hours}h {mins}m</p>"
        f"<p>ICT Entry Engine v1.5 | bayproject.fx</p>"
    )

@app.route("/health")
def health():
    return {"status": "ok", "bot": "running"}, 200

def run():
    app.run(host="0.0.0.0", port=8000)

def keep_alive():
    t = Thread(target=run)
    t.daemon = True
    t.start()
    print("[OK] Keep-alive server berjalan di port 8080")
