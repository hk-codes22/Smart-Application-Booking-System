from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
import sqlite3
import hashlib
import os

app = Flask(__name__)
app.secret_key = "smart_appointment_secret_2024"

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "appointments.db")

priority_queue = []

def connect_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def setup_database():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY,
        password TEXT,
        role TEXT DEFAULT 'user'
    )""")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS doctors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE
    )""")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        doctor TEXT,
        time TEXT,
        priority INTEGER,
        FOREIGN KEY(username) REFERENCES users(username)
    )""")

    for name in ["Dr. Sharma", "Dr. Mehta", "Dr. Patel", "Dr. Arora"]:
        cur.execute("INSERT OR IGNORE INTO doctors (name) VALUES (?)", (name,))

    conn.commit()
    conn.close()

def hash_password(password):
    return hashlib.sha256(password.encode()).hexdigest()

def login_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if "username" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

@app.route("/")
def index():
    if "username" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        if not username or not password:
            flash("All fields are required.", "error")
            return render_template("register.html")
        if len(username) < 3:
            flash("Username must be at least 3 characters.", "error")
            return render_template("register.html")
        if len(password) < 5:
            flash("Password must be at least 5 characters.", "error")
            return render_template("register.html")
        # FIX 6: Prevent password from being the same as username
        if password.lower() == username.lower():
            flash("Password cannot be the same as your username.", "error")
            return render_template("register.html")

        conn = connect_db()
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO users VALUES (?, ?, ?)",
                        (username, hash_password(password), "user"))
            conn.commit()
            flash("Registration successful! Please log in.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("Username already exists.", "error")
        finally:
            conn.close()

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        conn = connect_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username=? AND password=?",
                    (username, hash_password(password)))
        user = cur.fetchone()
        conn.close()

        if user:
            session["username"] = username
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid username or password.", "error")

    return render_template("login.html")

@app.route("/logout")
def logout():
    session.pop("username", None)
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    conn = connect_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM appointments
        WHERE username = ?
        ORDER BY priority ASC, time ASC
    """, (session["username"],))
    appointments = [dict(row) for row in cur.fetchall()]
    conn.close()
    return render_template("dashboard.html",
                           username=session["username"],
                           appointments=appointments)

@app.route("/book", methods=["GET", "POST"])
@login_required
def book():
    conn = connect_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM doctors")
    doctors = [dict(r) for r in cur.fetchall()]

    if request.method == "POST":
        doctor_id = request.form.get("doctor_id")
        time = request.form.get("time", "").strip().upper()
        priority = request.form.get("priority")

        if not doctor_id or not time or not priority:
            flash("All fields are required.", "error")
            conn.close()
            return render_template("booking.html", doctors=doctors)

        # Validate time format
        import re
        if not re.match(r"^\d{1,2}(AM|PM)$", time):
            flash("Enter time in format like 10AM or 2PM.", "error")
            conn.close()
            return render_template("booking.html", doctors=doctors)

        priority = int(priority)

        cur.execute("SELECT name FROM doctors WHERE id=?", (doctor_id,))
        row = cur.fetchone()
        if not row:
            flash("Doctor not found.", "error")
            conn.close()
            return render_template("booking.html", doctors=doctors)

        doctor = row["name"]

        username = session["username"]

        #If the user already owns this exact slot, do nothing
        cur.execute("SELECT * FROM appointments WHERE username=? AND doctor=? AND time=?",
                    (username, doctor, time))
        if cur.fetchone():
            flash(f"You already have an appointment with {doctor} at {time}.", "info")
            conn.close()
            return redirect(url_for("dashboard"))

        #Prevent booking same time slot with a different doctor
        cur.execute("SELECT * FROM appointments WHERE username=? AND time=?",
                    (username, time))
        if cur.fetchone():
            flash(f"You already have an appointment at {time} with another doctor. You cannot book two doctors at the same time.", "error")
            conn.close()
            return render_template("booking.html", doctors=doctors)

        # Check if slot is taken by someone else
        cur.execute("SELECT * FROM appointments WHERE doctor=? AND time=?",
                    (doctor, time))
        existing = cur.fetchone()

        if existing:
            #Prevent duplicate queue entries for same user+doctor+time
            already_queued = any(
                e[1] == username and e[2] == doctor and e[3] == time
                for e in priority_queue
            )
            if already_queued:
                flash(f"You are already in the waiting queue for {doctor} at {time}.", "info")
                conn.close()
                return redirect(url_for("dashboard"))

            #Priority preemption — emergency (priority=1) can displace a normal (priority=2) patient
            if priority == 1 and existing["priority"] == 2:
                # Move the existing normal patient to the waiting queue
                displaced_user = existing["username"]
                displaced_priority = existing["priority"]
                priority_queue.append((displaced_priority, displaced_user, doctor, time))
                priority_queue.sort()

                # Give the slot to the emergency patient
                cur.execute("DELETE FROM appointments WHERE doctor=? AND time=?", (doctor, time))
                cur.execute("""
                    INSERT INTO appointments (username, doctor, time, priority)
                    VALUES (?, ?, ?, ?)
                """, (username, doctor, time, priority))
                conn.commit()
                conn.close()
                flash(f"Emergency priority granted. You have been booked with {doctor} at {time}. The previous patient has been moved to the waiting queue.", "success")
                return redirect(url_for("dashboard"))

            priority_queue.append((priority, username, doctor, time))
            priority_queue.sort()
            flash(f"Slot {time} with {doctor} is already taken. You've been added to the waiting queue!", "warning")
            conn.close()
            return redirect(url_for("dashboard"))

        cur.execute("""
            INSERT INTO appointments (username, doctor, time, priority)
            VALUES (?, ?, ?, ?)
        """, (username, doctor, time, priority))
        conn.commit()
        conn.close()
        flash("Appointment booked successfully!", "success")
        return redirect(url_for("dashboard"))

    conn.close()
    return render_template("booking.html", doctors=doctors)

@app.route("/reschedule/<int:appt_id>", methods=["POST"])
@login_required
def reschedule(appt_id):
    new_time = request.form.get("new_time", "").strip().upper()
    import re
    if not re.match(r"^\d{1,2}(AM|PM)$", new_time):
        flash("Enter time in format like 10AM or 2PM.", "error")
        return redirect(url_for("dashboard"))

    conn = connect_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id=? AND username=?",
                (appt_id, session["username"]))
    if not cur.fetchone():
        flash("Appointment not found or not yours.", "error")
        conn.close()
        return redirect(url_for("dashboard"))

    cur.execute("UPDATE appointments SET time=? WHERE id=?", (new_time, appt_id))
    conn.commit()
    conn.close()
    flash("Appointment rescheduled successfully!", "success")
    return redirect(url_for("dashboard"))

@app.route("/cancel/<int:appt_id>", methods=["POST"])
@login_required
def cancel(appt_id):
    conn = connect_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id=? AND username=?",
                (appt_id, session["username"]))
    if not cur.fetchone():
        flash("Appointment not found or not yours.", "error")
        conn.close()
        return redirect(url_for("dashboard"))

    cur.execute("DELETE FROM appointments WHERE id=?", (appt_id,))
    conn.commit()
    conn.close()
    flash("Appointment cancelled.", "success")
    return redirect(url_for("dashboard"))

@app.route("/queue")
@login_required
def queue():
    return render_template("queue.html",
                           username=session["username"],
                           queue=priority_queue)

if __name__ == "__main__":
    setup_database()
    app.run(debug=True, port=5000)
