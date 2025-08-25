from flask import Flask, request, jsonify
from flask_cors import CORS
import os
import mysql.connector
from mysql.connector import Error
import bcrypt
import jwt
import datetime
from dotenv import load_dotenv

load_dotenv()

JWT_SECRET = os.getenv("JWT_SECRET", "thisisasecret")
JWT_ALG = "HS256"

DB_CONFIG = {
	"host": os.getenv("MYSQL_HOST", "localhost"),
	"user": os.getenv("MYSQL_USER", "root"),
	"password": os.getenv("MYSQL_PASSWORD", "diya"),
	"database": os.getenv("MYSQL_DATABASE", "typing_test"),
}

COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
co = None

app = Flask(__name__)
CORS(app)


def get_db():
	return mysql.connector.connect(**DB_CONFIG)


def init_db():
	try:
		conn = get_db()
		cur = conn.cursor()
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS users (
				id INT AUTO_INCREMENT PRIMARY KEY,
				username VARCHAR(255),
				email VARCHAR(255) UNIQUE NOT NULL,
				password_hash VARCHAR(255) NOT NULL,
				created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
			);
			"""
		)
		# Ensure username column exists for older installs
		try:
			cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS username VARCHAR(255)")
		except Exception:
			pass
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS scores (
				id INT AUTO_INCREMENT PRIMARY KEY,
				user_id INT,
				wpm INT NOT NULL,
				accuracy FLOAT NOT NULL,
				mode ENUM('solo','ghost') DEFAULT 'solo',
				created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
				FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
			);
			"""
		)
		conn.commit()
		cur.close()
		conn.close()
	except Error as e:
		print("DB init error:", e)


@app.get("/api/health")
def health():
	return {"status": "ok"}


@app.post("/api/auth/register")
def register():
	data = request.get_json(force=True)
	username = data.get("username", "").strip() or None
	email = data.get("email", "").strip().lower()
	password = data.get("password", "")
	if not email or not password:
		return jsonify({"error": "Email and password required"}), 400
	password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
	try:
		conn = get_db()
		cur = conn.cursor()
		if not username:
			username = email.split("@")[0]
		cur.execute("INSERT INTO users (username, email, password_hash) VALUES (%s, %s, %s)", (username, email, password_hash))
		conn.commit()
		user_id = cur.lastrowid
		cur.close()
		conn.close()
		return {"message": "registered", "userId": user_id}
	except Error as e:
		return jsonify({"error": str(e)}), 400


@app.post("/api/auth/login")
def login():
	data = request.get_json(force=True)
	email = data.get("email", "").strip().lower()
	password = data.get("password", "")
	try:
		conn = get_db()
		cur = conn.cursor(dictionary=True)
		cur.execute("SELECT * FROM users WHERE email=%s", (email,))
		user = cur.fetchone()
		cur.close()
		conn.close()
		if not user or not bcrypt.checkpw(password.encode(), user["password_hash"].encode()):
			return jsonify({"error": "Invalid credentials"}), 401
		payload = {
			"sub": user["id"],
			"email": user["email"],
			"exp": datetime.datetime.utcnow() + datetime.timedelta(days=7),
		}
		token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)
		return {"token": token}
	except Error as e:
		return jsonify({"error": str(e)}), 400


def require_auth(fn):
	from functools import wraps

	@wraps(fn)
	def wrapper(*args, **kwargs):
		headers = request.headers
		auth = headers.get("Authorization", "")
		if not auth.startswith("Bearer "):
			return jsonify({"error": "Unauthorized"}), 401
		token = auth.split(" ", 1)[1]
		try:
			payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
			request.user = payload
		except Exception:
			return jsonify({"error": "Unauthorized"}), 401
		return fn(*args, **kwargs)

	return wrapper


@app.get("/api/text")
def get_text():
	# Deprecated in favor of frontend generation using random-words.
	count = int(request.args.get("count", 80))
	fallback = (
		"surface pattern ran star better while memory light road simple river cloud "
		"window quiet early green water sound letter winter soft hill forest plain "
		"stone bridge small city rapid bright shadow clear gentle steady narrow wide"
	).split()
	import random
	words = [random.choice(fallback) for _ in range(count)]
	return {"text": " ".join(words)}

@app.post("/api/charstats")
@require_auth
def save_char_stats():
	data = request.get_json(force=True)
	try:
		conn = get_db()
		cur = conn.cursor()
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS char_stats (
				id INT AUTO_INCREMENT PRIMARY KEY,
				user_id INT,
				passage_hash VARCHAR(64),
				idx_int INT,
				correct TINYINT(1),
				created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
				FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
			)
			"""
		)
		rows = []
		passage = str(data.get("passage", ""))
		p_hash = str(abs(hash(passage)))
		for s in data.get("stats", []):
			idx = int(s.get("index", 0))
			corr = 1 if bool(s.get("correct", False)) else 0
			rows.append((request.user["sub"], p_hash, idx, corr))
		if rows:
			cur.executemany(
				"INSERT INTO char_stats (user_id, passage_hash, idx_int, correct) VALUES (%s,%s,%s,%s)",
				rows,
			)
		conn.commit()
		cur.close(); conn.close()
		return {"message": "saved"}
	except Error as e:
		return jsonify({"error": str(e)}), 400


@app.post("/api/scores")
@require_auth
def submit_score():
	data = request.get_json(force=True)
	wpm = int(data.get("wpm", 0))
	accuracy = float(data.get("accuracy", 0.0))
	mode = data.get("mode", "solo")
	try:
		conn = get_db()
		cur = conn.cursor()
		cur.execute(
			"INSERT INTO scores (user_id, wpm, accuracy, mode) VALUES (%s, %s, %s, %s)",
			(request.user["sub"], wpm, accuracy, mode),
		)
		conn.commit()
		cur.close()
		conn.close()
		return {"message": "saved"}
	except Error as e:
		return jsonify({"error": str(e)}), 400


@app.get("/api/leaderboard")
def leaderboard():
	limit = int(request.args.get("limit", 20))
	try:
		conn = get_db()
		cur = conn.cursor(dictionary=True)
		cur.execute(
			"""
			SELECT 
				u.username,
				u.email,
				bw.max_wpm AS wpm,
				MAX(s.accuracy) AS accuracy,
				MIN(s.mode) AS mode,
				MAX(s.created_at) AS created_at
			FROM (
				SELECT user_id, MAX(wpm) AS max_wpm
				FROM scores
				GROUP BY user_id
			) bw
			JOIN scores s ON s.user_id = bw.user_id AND s.wpm = bw.max_wpm
			LEFT JOIN users u ON u.id = bw.user_id
			GROUP BY bw.user_id, u.username, u.email, bw.max_wpm
			ORDER BY wpm DESC, accuracy DESC
			LIMIT %s
			""",
			(limit,),
		)
		rows = cur.fetchall()
		cur.close()
		conn.close()
		return {"items": rows}
	except Error as e:
		return jsonify({"error": str(e)}), 400


if __name__ == "__main__":
	init_db()
	app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=True)


