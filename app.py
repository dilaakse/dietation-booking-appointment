from __future__ import annotations

import os
import sqlite3
from datetime import datetime

from flask import Flask, g, redirect, render_template, request, session, url_for, flash
from werkzeug.security import generate_password_hash, check_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "instance", "app.db")


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "dev-secret-change-me"
    os.makedirs(os.path.join(APP_DIR, "instance"), exist_ok=True)

    def init_db() -> None:
        db = sqlite3.connect(DB_PATH)
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              username TEXT NOT NULL UNIQUE,
              password_hash TEXT NOT NULL,
              role TEXT NOT NULL CHECK(role IN ('customer','admin'))
            );
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS slots (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              slot_dt TEXT NOT NULL UNIQUE,
              duration_min INTEGER NOT NULL DEFAULT 30
            );
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS appointments (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              slot_id INTEGER NOT NULL UNIQUE,
              price REAL NOT NULL,
              payment_method TEXT NOT NULL CHECK(payment_method IN ('cash','online_simulated')),
              payment_status TEXT NOT NULL CHECK(payment_status IN ('pending','paid')) DEFAULT 'pending',
              created_at TEXT NOT NULL,
              FOREIGN KEY(user_id) REFERENCES users(id),
              FOREIGN KEY(slot_id) REFERENCES slots(id)
            );
            """
        )
        db.commit()
        db.close()

    def get_db() -> sqlite3.Connection:
        if "db" not in g:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.before_request
    def _ensure_db():
        init_db()

    @app.teardown_appcontext
    def close_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def require_login():
        if "user_id" not in session:
            return redirect(url_for("login"))
        return None

    def require_role(role: str):
        if session.get("role") != role:
            flash("Access denied.", "error")
            return redirect(url_for("index"))
        return None

    @app.route("/")
    def index():
        if "user_id" in session:
            return redirect(url_for("admin" if session.get("role") == "admin" else "customer"))
        return redirect(url_for("login"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            role = request.form.get("role", "customer")

            if not username or not password:
                flash("Username and password are required.", "error")
                return render_template("register.html")

            if role not in ("customer", "admin"):
                role = "customer"

            db = get_db()
            try:
                db.execute(
                    "INSERT INTO users(username, password_hash, role) VALUES(?,?,?)",
                    (username, generate_password_hash(password), role),
                )
                db.commit()
            except sqlite3.IntegrityError:
                flash("Username already exists.", "error")
                return render_template("register.html")

            flash("Registered successfully. Please login.", "ok")
            return redirect(url_for("login"))

        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")

            db = get_db()
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if user is None or not check_password_hash(user["password_hash"], password):
                flash("Invalid credentials.", "error")
                return render_template("login.html")

            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            return redirect(url_for("index"))

        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # -------- CUSTOMER --------
    @app.route("/customer", methods=["GET", "POST"])
    def customer():
        red = require_login()
        if red:
            return red
        red = require_role("customer")
        if red:
            return red

        db = get_db()

        if request.method == "POST":
            slot_id = request.form.get("slot_id")
            payment_method = request.form.get("payment_method", "cash")
            if payment_method not in ("cash", "online_simulated"):
                payment_method = "cash"

            price = 350.0  # MVP fixed price

            if not slot_id:
                flash("Please select a slot.", "error")
                return redirect(url_for("customer"))

            try:
                db.execute(
                    """
                    INSERT INTO appointments(user_id, slot_id, price, payment_method, payment_status, created_at)
                    VALUES(?,?,?,?, 'pending', ?)
                    """,
                    (session["user_id"], slot_id, price, payment_method, datetime.utcnow().isoformat()),
                )
                db.commit()
                flash("Appointment booked successfully (payment: pending).", "ok")
            except sqlite3.IntegrityError:
                flash("This slot is already booked. Please choose another one.", "error")

            return redirect(url_for("customer"))

        available_slots = db.execute(
            """
            SELECT s.id, s.slot_dt, s.duration_min
            FROM slots s
            LEFT JOIN appointments a ON a.slot_id = s.id
            WHERE a.id IS NULL
            ORDER BY s.slot_dt ASC
            """
        ).fetchall()

        my_appointments = db.execute(
            """
            SELECT a.id, s.slot_dt, s.duration_min, a.price, a.payment_method, a.payment_status
            FROM appointments a
            JOIN slots s ON s.id = a.slot_id
            WHERE a.user_id = ?
            ORDER BY s.slot_dt DESC
            """,
            (session["user_id"],),
        ).fetchall()

        return render_template("customer.html", available_slots=available_slots, my_appointments=my_appointments)

    # -------- ADMIN --------
    @app.route("/admin", methods=["GET", "POST"])
    def admin():
        red = require_login()
        if red:
            return red
        red = require_role("admin")
        if red:
            return red

        db = get_db()

        if request.method == "POST" and request.form.get("action") == "add_slot":
            slot_dt = request.form.get("slot_dt", "").strip()
            duration_min = int(request.form.get("duration_min", "30") or 30)

            if not slot_dt:
                flash("Slot date/time is required.", "error")
                return redirect(url_for("admin"))

            try:
                dt = datetime.fromisoformat(slot_dt)  # from datetime-local
                dt_iso = dt.isoformat(timespec="minutes")
                db.execute("INSERT INTO slots(slot_dt, duration_min) VALUES(?,?)", (dt_iso, duration_min))
                db.commit()
                flash("Slot created.", "ok")
            except ValueError:
                flash("Invalid date/time format.", "error")
            except sqlite3.IntegrityError:
                flash("This slot already exists.", "error")

            return redirect(url_for("admin"))

        if request.method == "POST" and request.form.get("action") == "mark_paid":
            appt_id = request.form.get("appointment_id")
            if appt_id:
                db.execute("UPDATE appointments SET payment_status='paid' WHERE id=?", (appt_id,))
                db.commit()
                flash("Marked as paid.", "ok")
            return redirect(url_for("admin"))

        slots = db.execute("SELECT * FROM slots ORDER BY slot_dt ASC").fetchall()

        appointments = db.execute(
            """
            SELECT a.id, u.username, s.slot_dt, a.price, a.payment_method, a.payment_status
            FROM appointments a
            JOIN users u ON u.id = a.user_id
            JOIN slots s ON s.id = a.slot_id
            ORDER BY s.slot_dt DESC
            """
        ).fetchall()

        revenue = db.execute(
            "SELECT COALESCE(SUM(price), 0) AS total FROM appointments WHERE payment_status='paid'"
        ).fetchone()["total"]

        return render_template("admin.html", slots=slots, appointments=appointments, revenue=revenue)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
