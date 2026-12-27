
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
import mysql.connector
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from functools import wraps
import os
import uuid
from dotenv import load_dotenv
import smtplib
import ssl
import secrets
import time
from email.message import EmailMessage

load_dotenv()

def send_otp_email(receiver_email, otp):

    sender_email = os.getenv("MAIL_USERNAME")
    app_password = os.getenv("MAIL_PASSWORD", "").replace(" ", "").strip()

    if not sender_email or not app_password:
        print("Gmail settings are missing.")
        return False

    message = EmailMessage()
    message["Subject"] = "SkillSync - Password Reset OTP"
    message["From"] = sender_email
    message["To"] = receiver_email

    message.set_content(f"""
Hello,

Your SkillSync password reset verification code is: {otp}

This code is valid for 5 minutes.

If you did not request this, please ignore this email.

Regards,
SkillSync Team
""")

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:

            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()

            server.login(sender_email, app_password)
            server.send_message(message)

        return True

    except Exception as error:
        print("OTP Email Error:", error)
        return False


app = Flask(__name__)
from flask_socketio import SocketIO, join_room, leave_room, emit

socketio = SocketIO(app, cors_allowed_origins=None)

app.secret_key = os.environ.get("SKILLSYNC_SECRET_KEY")

# FILE UPLOAD SETTINGS

UPLOAD_FOLDER = os.path.join(app.root_path, 'static', 'uploads')

ALLOWED_EXTENSIONS = {
    'pdf', 'png', 'jpg', 'jpeg',
    'mp4', 'doc', 'docx', 'ppt', 'pptx'
}

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


# ==========================================
# MYSQL DATABASE CONNECTION
# ==========================================

def get_db_connection():
    return mysql.connector.connect(
        host=os.getenv("MYSQL_HOST", "localhost"),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        database=os.getenv("MYSQL_DATABASE", "skillsync_db"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        connection_timeout=10
    )


# ==========================================
# FILE VALIDATION
# ==========================================

def allowed_file(filename):
    return (
        '.' in filename and
        filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS
    )

# =====================================
# PRIVATE VIDEO CALL SIGNALING
# =====================================

active_call_rooms = {}
pending_call_requests = {}


def get_call_partner(exchange_id, student_id):
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT
                e.requester_id,
                e.receiver_id,
                requester.name AS requester_name,
                receiver.name AS receiver_name
            FROM exchanges e
            JOIN students requester
                ON requester.id = e.requester_id
            JOIN students receiver
                ON receiver.id = e.receiver_id
            WHERE e.id = %s
              AND e.status = 'Accepted'
              AND (e.requester_id = %s OR e.receiver_id = %s)
        """, (exchange_id, student_id, student_id))

        exchange = cursor.fetchone()

        if not exchange:
            return None

        if exchange["requester_id"] == student_id:
            return {
                "id": exchange["receiver_id"],
                "name": exchange["receiver_name"]
            }

        return {
            "id": exchange["requester_id"],
            "name": exchange["requester_name"]
        }

    finally:
        cursor.close()
        db.close()


@socketio.on("connect")
def handle_socket_connect():
    student_id = session.get("student_id")

    if student_id:
        join_room(f"student_{student_id}")


@socketio.on("call_request")
def handle_call_request(data):
    student_id = session.get("student_id")

    if not student_id:
        emit("call_error", {"message": "Please log in first."})
        return

    try:
        exchange_id = int(data.get("exchange_id"))
    except (TypeError, ValueError):
        emit("call_error", {"message": "Invalid exchange."})
        return

    partner = get_call_partner(exchange_id, student_id)

    if not partner:
        emit("call_error", {"message": "You cannot call this student."})
        return

    room = f"private_call_{exchange_id}"

    pending_call_requests[exchange_id] = {
        "caller_sid": request.sid,
        "caller_id": student_id,
        "receiver_id": partner["id"]
    }

    active_call_rooms[request.sid] = room
    join_room(room)

    emit(
        "incoming_call",
        {
            "exchange_id": exchange_id,
            "caller_name": session.get("student_name", "Student")
        },
        room=f"student_{partner['id']}"
    )

    emit("call_request_sent", {
        "message": "Calling " + partner["name"] + "..."
    })


@socketio.on("accept_call")
def handle_accept_call(data):
    student_id = session.get("student_id")

    if not student_id:
        emit("call_error", {"message": "Please log in first."})
        return

    try:
        exchange_id = int(data.get("exchange_id"))
    except (TypeError, ValueError):
        emit("call_error", {"message": "Invalid exchange."})
        return

    pending = pending_call_requests.get(exchange_id)

    if not pending or pending["receiver_id"] != student_id:
        emit("call_error", {"message": "This call request is no longer available."})
        return

    if not get_call_partner(exchange_id, student_id):
        emit("call_error", {"message": "You cannot join this call."})
        return

    room = f"private_call_{exchange_id}"

    active_call_rooms[request.sid] = room
    join_room(room)

    pending_call_requests.pop(exchange_id, None)

    emit(
        "call_accepted",
        {"exchange_id": exchange_id},
        room=room,
        include_self=False
    )


@socketio.on("decline_call")
def handle_decline_call(data):
    student_id = session.get("student_id")

    try:
        exchange_id = int(data.get("exchange_id"))
    except (TypeError, ValueError):
        return

    pending = pending_call_requests.get(exchange_id)

    if not pending or pending["receiver_id"] != student_id:
        return

    caller_sid = pending["caller_sid"]

    pending_call_requests.pop(exchange_id, None)

    emit(
        "call_declined",
        {"message": "The other student declined your call."},
        room=caller_sid
    )


@socketio.on("call_offer")
def handle_call_offer(data):
    room = active_call_rooms.get(request.sid)

    if room:
        emit("call_offer", data, room=room, include_self=False)


@socketio.on("call_answer")
def handle_call_answer(data):
    room = active_call_rooms.get(request.sid)

    if room:
        emit("call_answer", data, room=room, include_self=False)


@socketio.on("call_ice_candidate")
def handle_call_ice_candidate(data):
    room = active_call_rooms.get(request.sid)

    if room:
        emit("call_ice_candidate", data, room=room, include_self=False)


@socketio.on("leave_call")
def handle_leave_call():
    room = active_call_rooms.pop(request.sid, None)

    if room:
        leave_room(room)
        emit("call_peer_left", {}, room=room)


@socketio.on("disconnect")
def handle_disconnect():
    room = active_call_rooms.pop(request.sid, None)

    if room:
        leave_room(room)
        emit("call_peer_left", {}, room=room)

    for exchange_id, pending in list(pending_call_requests.items()):
        if pending["caller_sid"] == request.sid:
            pending_call_requests.pop(exchange_id, None)

# ==========================================
# LOGIN REQUIRED DECORATOR
# ==========================================

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'student_id' not in session:
            flash("Please login first.")
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(route_function):
    @wraps(route_function)
    def wrapper(*args, **kwargs):
        if "admin_id" not in session:
            return redirect(url_for("admin_login"))
        return route_function(*args, **kwargs)
    return wrapper


# ==========================================
# GLOBAL NOTIFICATION COUNT
# ==========================================

@app.context_processor
def inject_notification_count():
    unread_notification_count = 0
    pending_incoming_count = 0

    if 'student_id' in session:
        db = None
        cursor = None

        try:
            db = get_db_connection()
            cursor = db.cursor()

            # Count unread notifications
            cursor.execute(
                """
                SELECT COUNT(*)
                FROM notifications
                WHERE student_id = %s
                AND is_read = FALSE
                """,
                (session['student_id'],)
            )

            result = cursor.fetchone()
            unread_notification_count = result[0] if result else 0

            # Count pending incoming exchange requests
            cursor.execute(
                """
                SELECT COUNT(*)
                FROM exchanges
                WHERE receiver_id = %s
                AND status = 'Pending'
                """,
                (session['student_id'],)
            )

            result = cursor.fetchone()
            pending_incoming_count = result[0] if result else 0

        except mysql.connector.Error as error:
            print("Notification Count Error:", error)

        finally:
            if cursor:
                cursor.close()
            if db:
                db.close()

    return {
        'unread_notification_count': unread_notification_count,
        'pending_incoming_count': pending_incoming_count
    }

# ==========================================
# TEST MYSQL CONNECTION
# ==========================================

try:
    db = get_db_connection()
    print("MySQL Connected Successfully!")
    db.close()
except Exception as e:
    print("MySQL Connection Error:", e)


# ==========================================
# HOME PAGE
# ==========================================
# ADMIN LOGIN
@app.route("/admin-login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        db = get_db_connection()

        cursor = db.cursor(dictionary=True)

        cursor.execute(
            "SELECT * FROM admin_users WHERE email = %s",
            (email,)
        )
        admin = cursor.fetchone()

        cursor.close()
        db.close()

        if admin and check_password_hash(
            admin["password_hash"], password
        ):
            session.clear()
            session["admin_id"] = admin["id"]
            session["admin_name"] = admin["name"]

            return redirect(url_for("admin_dashboard"))

        flash("Invalid admin email or password.")

    return render_template("admin_login.html")


# ADMIN DASHBOARD
@app.route("/admin-dashboard")
@admin_required
def admin_dashboard():

    db = get_db_connection()

    cursor = db.cursor(dictionary=True)

    cursor.execute("SELECT COUNT(*) AS total FROM students")
    total_students = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM skill_analysis")
    total_analyses = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM exchanges")
    total_exchanges = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM resources")
    total_resources = cursor.fetchone()["total"]

    cursor.execute(
        "SELECT id, name, email FROM students ORDER BY id DESC"
    )
    students = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        "admin_dashboard.html",
        total_students=total_students,
        total_analyses=total_analyses,
        total_exchanges=total_exchanges,
        total_resources=total_resources,
        students=students
    )


# ADMIN LOGOUT
@app.route("/admin-logout")
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))

@app.route('/')
def home():
    return render_template('index.html')


app.add_url_rule('/', endpoint='index', view_func=home)


# ==========================================
# REGISTRATION PAGE
# ==========================================

@app.route('/register', methods=['GET', 'POST'])
def register():

    if request.method == 'POST':

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        student_id = request.form.get('student_id', '').strip()
        password = request.form.get('password', '')

        # Check required fields first
        if not name or not email or not student_id or not password:
            flash("Please fill in all registration fields.")
            return render_template('register.html')

        # Strong password validation
        if (
            len(password) < 8
            or not any(char.isupper() for char in password)
            or not any(char.isdigit() for char in password)
            or not any(not char.isalnum() for char in password)
        ):
            flash(
                "Password must contain at least 8 characters, "
                "1 uppercase letter, 1 number and 1 special character."
            )
            return render_template('register.html')

        password_hash = generate_password_hash(password)

        db = get_db_connection()
        cursor = db.cursor()

        try:
            cursor.execute(
                """
                INSERT INTO students
                (name, email, student_id, password_hash)
                VALUES (%s, %s, %s, %s)
                """,
                (name, email, student_id, password_hash)
            )

            db.commit()
            flash("Registration successful. Please log in.")
            return redirect(url_for('login'))

        except mysql.connector.Error as error:
            db.rollback()
            print("Registration Error:", error)
            flash("Registration failed. Email or Student ID may already exist.")
            return render_template('register.html')

        finally:
            cursor.close()
            db.close()

    return render_template('register.html')

# ==========================================
# SECURITY QUESTION SETUP
# ==========================================

@app.route('/security-setup', methods=['GET', 'POST'])
def security_setup():

    # New students arrive here after registration.
    # Existing students can access this page after logging in.
    student_id = session.get('pending_security_setup_student_id')

    if not student_id:
        student_id = session.get('student_id')

    if not student_id:
        flash("Please register or log in first.")
        return redirect(url_for('register'))

    allowed_questions = [
        "What was the name of your first school?",
        "What is the name of your first pet?",
        "What is your favourite subject?",
        "What city were you born in?"
    ]

    if request.method == 'POST':

        question = request.form.get('security_question', '').strip()
        answer = request.form.get('security_answer', '').strip().lower()

        if question not in allowed_questions or not answer:
            flash("Please select a question and enter your answer.")
            return render_template('security_setup.html')

        answer_hash = generate_password_hash(answer)

        db = get_db_connection()
        cursor = db.cursor()

        try:
            cursor.execute(
                """
                UPDATE students
                SET security_question = %s,
                    security_answer_hash = %s
                WHERE id = %s
                """,
                (question, answer_hash, student_id)
            )

            db.commit()

            session.pop('pending_security_setup_student_id', None)

            flash("Security details saved successfully. Please log in.")

            return redirect(url_for('login'))

        except mysql.connector.Error as error:
            db.rollback()
            print("Security Setup Error:", error)
            flash("Unable to save security details. Please try again.")

        finally:
            cursor.close()
            db.close()

    return render_template('security_setup.html')


# ==========================================
# LOGIN PAGE
# ==========================================

@app.route('/login', methods=['GET', 'POST'])
def login():

    if request.method == 'POST':

        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        if not email or not password:
            flash("Please enter your email and password.")
            return render_template('login.html')

        db = get_db_connection()
        cursor = db.cursor(dictionary=True)

        try:
            cursor.execute(
                """
                SELECT id, name, email, password_hash
                FROM students
                WHERE email = %s
                """,
                (email,)
            )

            student = cursor.fetchone()

            if (
                student
                and check_password_hash(
                    student['password_hash'],
                    password
                )
            ):

                session.clear()
                session['student_id'] = student['id']
                session['student_name'] = student['name']

                flash("Login successful!")

                return redirect(url_for('dashboard'))

            flash("Invalid email or password.")

        except mysql.connector.Error as error:
            print("Login Error:", error)
            flash("Unable to log in. Please try again.")

        finally:
            cursor.close()
            db.close()

    return render_template('login.html')


# ==========================================
# FORGOT PASSWORD - GMAIL OTP
# ==========================================

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():

    if request.method == 'POST':

        action = request.form.get('action', '')

        # --------------------------------------
        # STEP 1: SEND OTP TO REGISTERED GMAIL
        # --------------------------------------

        if action == 'send_otp':

            email = request.form.get('email', '').strip().lower()

            if not email:
                flash("Please enter your registered Gmail address.")
                return render_template('forgot_password.html')

            db = None
            cursor = None

            try:
                db = get_db_connection()
                cursor = db.cursor(dictionary=True)

                cursor.execute(
                    "SELECT id FROM students WHERE email = %s",
                    (email,)
                )

                student = cursor.fetchone()

                if not student:
                    flash("No account was found with this email address.")
                    return render_template('forgot_password.html')

                # Generate a six-digit OTP
                otp = f"{secrets.randbelow(1000000):06d}"

                # Send OTP to Gmail
                if send_otp_email(email, otp):

                    # Clear previous reset information
                    session.pop('password_reset_verified', None)
                    session.pop('password_reset_student_id', None)

                    # Store hashed OTP and expiry in session
                    session['password_reset_student_id'] = student['id']
                    session['password_reset_otp_hash'] = generate_password_hash(otp)
                    session['password_reset_otp_expiry'] = int(time.time()) + 300
                    session['password_reset_otp_attempts'] = 0
                    session['password_reset_otp_sent'] = True
                    session['password_reset_email'] = email

                    flash("OTP sent successfully to your registered Gmail.")
                    return render_template(
                        'forgot_password.html',
                        otp_sent=True
                    )

                flash("Unable to send OTP. Please check your Gmail settings.")
                return render_template('forgot_password.html')

            except mysql.connector.Error as error:
                print("Send OTP Database Error:", error)
                flash("Unable to process your request. Please try again.")
                return render_template('forgot_password.html')

            finally:
                if cursor:
                    cursor.close()
                if db:
                    db.close()

        # --------------------------------------
        # STEP 2: VERIFY THE OTP
        # --------------------------------------

        elif action == 'verify_otp':

            entered_otp = request.form.get('otp', '').strip()

            otp_hash = session.get('password_reset_otp_hash')
            expiry = session.get('password_reset_otp_expiry')

            if not otp_hash or not expiry:
                flash("Please request a new OTP.")
                return render_template('forgot_password.html')

            if int(time.time()) > expiry:
                session.pop('password_reset_otp_hash', None)
                session.pop('password_reset_otp_expiry', None)
                session.pop('password_reset_otp_sent', None)
                session.pop('password_reset_otp_attempts', None)

                flash("OTP expired. Please request a new OTP.")
                return render_template('forgot_password.html')

            attempts = session.get('password_reset_otp_attempts', 0)

            if attempts >= 5:
                session.pop('password_reset_otp_hash', None)
                session.pop('password_reset_otp_expiry', None)
                session.pop('password_reset_otp_sent', None)
                session.pop('password_reset_otp_attempts', None)

                flash("Too many incorrect attempts. Please request a new OTP.")
                return render_template('forgot_password.html')

            if not entered_otp or not check_password_hash(otp_hash, entered_otp):

                session['password_reset_otp_attempts'] = attempts + 1

                flash("Incorrect OTP. Please try again.")
                return render_template(
                    'forgot_password.html',
                    otp_sent=True
                )

            # OTP verified successfully
            session['password_reset_verified'] = True

            session.pop('password_reset_otp_hash', None)
            session.pop('password_reset_otp_expiry', None)
            session.pop('password_reset_otp_sent', None)
            session.pop('password_reset_otp_attempts', None)

            flash("Verification successful! Create your new password.")

            return render_template('forgot_password.html',reset_step=True
            )


            # FINAL RETURN - handles opening the page
    return render_template(
        'forgot_password.html',
        otp_sent=session.get('password_reset_otp_sent', False),
        reset_step=session.get('password_reset_verified', False)
    )    


# ==========================================
# RESET PASSWORD
# ==========================================

@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():

    if not session.get('password_reset_verified'):
        flash("Please verify your Gmail OTP first.")
        return redirect(url_for('forgot_password'))

    student_id = session.get('password_reset_student_id')

    if not student_id:
        session.clear()
        flash("Please request a new password reset OTP.")
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':

        password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if (
            len(password) < 8
            or not any(char.isupper() for char in password)
            or not any(char.isdigit() for char in password)
            or not any(not char.isalnum() for char in password)
        ):
            flash(
                "Password must contain at least 8 characters, "
                "1 uppercase letter, 1 number and 1 special character."
            )
            return render_template(
                'forgot_password.html',
                reset_step=True
            )

        if password != confirm_password:
            flash("Passwords do not match.")
            return render_template(
                'forgot_password.html',
                reset_step=True
            )

        password_hash = generate_password_hash(password)

        db = None
        cursor = None

        try:
            db = get_db_connection()
            cursor = db.cursor()

            cursor.execute(
                """
                UPDATE students
                SET password_hash = %s
                WHERE id = %s
                """,
                (password_hash, student_id)
            )

            if cursor.rowcount != 1:
                db.rollback()
                flash("Student account not found.")
                return redirect(url_for('forgot_password'))

            db.commit()

            # Clear password reset session information
            session.pop('password_reset_student_id', None)
            session.pop('password_reset_verified', None)
            session.pop('password_reset_otp_hash', None)
            session.pop('password_reset_otp_expiry', None)
            session.pop('password_reset_otp_sent', None)
            session.pop('password_reset_otp_attempts', None)
            session.pop('password_reset_email', None)

            flash("Password reset successfully. Please log in.")
            return redirect(url_for('login'))

        except mysql.connector.Error as error:
            if db:
                db.rollback()

            print("Password Reset Error:", error)
            flash("Unable to reset password. Please try again.")

            return render_template(
                'forgot_password.html',
                reset_step=True
            )

        finally:
            if cursor:
                cursor.close()
            if db:
                db.close()

    return render_template(
        'forgot_password.html',
        reset_step=True
    )
# ==========================================
# STUDENT DASHBOARD
# ==========================================

@app.route('/dashboard')
@login_required
def dashboard():

    student_name = session.get('student_name', 'Student')

    return render_template(
        'dashboard.html',
        student_name=student_name
    )


# ==========================================
# MY PROFILE
# ==========================================

@app.route('/profile')
@login_required
def profile():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT id, name, email, student_id
            FROM students
            WHERE id = %s
            """,
            (session['student_id'],)
        )

        student = cursor.fetchone()

        if student is None:
            session.clear()
            return redirect(url_for('login'))

        return render_template('profile.html', student=student)

    finally:
        cursor.close()
        db.close()


# ==========================================
# SKILLS PAGE
# ==========================================

@app.route('/skills', methods=['GET', 'POST'])
@login_required
def skills():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        if request.method == 'POST':

            technical = request.form.get('technical', '').strip()
            soft = request.form.get('soft', '').strip()
            level = request.form.get('level', '').strip()
            interest = request.form.get('interest', '').strip()

            if not technical and not soft and not interest:
                flash("Please enter at least one skill.")
                return redirect(url_for('skills'))

            if level not in ['Beginner', 'Intermediate', 'Advanced']:
                flash("Please select your current skill level.")
                return redirect(url_for('skills'))

            cursor.execute(
                """
                INSERT INTO skill_analysis
                (student_id, technical_skills, soft_skills,
                 current_level, learning_interests)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    session['student_id'],
                    technical,
                    soft,
                    level,
                    interest
                )
            )

            db.commit()
            flash("Your skill analysis has been completed successfully!")

            return redirect(url_for('skills'))

        cursor.execute(
            """
            SELECT technical_skills, soft_skills,
                   current_level, learning_interests
            FROM skill_analysis
            WHERE student_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (session['student_id'],)
        )

        analysis = cursor.fetchone()
        recommendations = []

        if analysis:

            technical_list = [
                item.strip()
                for item in (analysis['technical_skills'] or '').split(',')
                if item.strip()
            ]

            interest_list = [
                item.strip()
                for item in (analysis['learning_interests'] or '').split(',')
                if item.strip()
            ]

            if technical_list:
                recommendations.append(
                    f"Practise {technical_list[0]} with coding exercises."
                )

            recommendations.append(
                "Build a small project to improve your practical skills."
            )

            if interest_list:
                recommendations.append(
                    f"Start learning {interest_list[0]} step by step."
                )

            recommendations.append(
                "Track your learning progress regularly."
            )

        return render_template(
            'skills.html',
            analysis=analysis,
            recommendations=recommendations
        )

    except mysql.connector.Error as error:
        db.rollback()
        print("Skill Analysis Error:", error)
        flash("Unable to process your skills. Please try again.")
        return redirect(url_for('skills'))

    finally:
        cursor.close()
        db.close()


# ==========================================
# MATCHING PAGE
# ==========================================

@app.route('/matching')
@login_required
def matching():

    search_skill = request.args.get('skill', '').strip()

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        query = """
            SELECT
                s.id,
                s.name,
                sa.technical_skills,
                sa.soft_skills,
                sa.current_level,
                sa.learning_interests
            FROM students s
            JOIN (
                SELECT student_id, MAX(id) AS latest_id
                FROM skill_analysis
                GROUP BY student_id
            ) latest ON s.id = latest.student_id
            JOIN skill_analysis sa ON sa.id = latest.latest_id
            WHERE s.id != %s
        """

        values = [session['student_id']]

        if search_skill:
            query += """
                AND (
                    sa.technical_skills LIKE %s
                    OR sa.soft_skills LIKE %s
                    OR sa.learning_interests LIKE %s
                )
            """

            search_value = f"%{search_skill}%"
            values.extend([search_value, search_value, search_value])

        query += " ORDER BY s.name"

        cursor.execute(query, tuple(values))
        students = cursor.fetchall()

        return render_template(
            'matching.html',
            students=students,
            search_skill=search_skill
        )

    finally:
        cursor.close()
        db.close()


# ==========================================
# SKILL EXCHANGE PAGE
# ==========================================

@app.route('/exchange', methods=['GET', 'POST'])
@login_required
def exchange():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        if request.method == 'POST':

            offered_skill = request.form.get('teachSkill', '').strip()
            wanted_skill = request.form.get('learnSkill', '').strip()
            learning_method = request.form.get('learningMode', '').strip()
            description = request.form.get('details', '').strip()
            receiver_id = request.form.get('receiver_id', '').strip()

            if not offered_skill or not wanted_skill or not learning_method:
                flash("Please complete all required fields.")
                return redirect(url_for('exchange'))

            if not receiver_id.isdigit():
                flash("Please select a student.")
                return redirect(url_for('exchange'))

            receiver_id = int(receiver_id)

            if receiver_id == session['student_id']:
                flash("You cannot send an exchange request to yourself.")
                return redirect(url_for('exchange'))

            cursor.execute(
                "SELECT id FROM students WHERE id = %s",
                (receiver_id,)
            )

            receiver = cursor.fetchone()

            if receiver is None:
                flash("Selected student does not exist.")
                return redirect(url_for('exchange'))

            cursor.execute(
                """
                INSERT INTO exchanges
                (requester_id, receiver_id, offered_skill,
                 wanted_skill, learning_method, description)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    session['student_id'],
                    receiver_id,
                    offered_skill,
                    wanted_skill,
                    learning_method,
                    description
                )
            )

            db.commit()
            flash("Your Skill Exchange Request has been submitted successfully!")

            return redirect(url_for('exchange'))

        cursor.execute(
            """
            SELECT id, name, student_id
            FROM students
            WHERE id != %s
            ORDER BY name
            """,
            (session['student_id'],)
        )

        students = cursor.fetchall()

        return render_template('exchange.html', students=students)

    except mysql.connector.Error as error:
        db.rollback()
        print("Exchange Error:", error)
        flash("Unable to process your exchange request. Please try again.")
        return redirect(url_for('exchange'))

    finally:
        cursor.close()
        db.close()


# ==========================================
# INCOMING EXCHANGE REQUESTS
# ==========================================

@app.route('/incoming-exchanges')
@login_required
def incoming_exchanges():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT
                e.*,
                s.name AS requester_name
            FROM exchanges e
            JOIN students s ON s.id = e.requester_id
            WHERE e.receiver_id = %s
            AND e.status = 'Pending'
            ORDER BY e.created_at DESC
            """,
            (session['student_id'],)
        )

        exchanges = cursor.fetchall()

        return render_template(
            'incoming_exchanges.html',
            exchanges=exchanges
        )

    finally:
        cursor.close()
        db.close()


# ==========================================
# ACCEPT OR REJECT EXCHANGE REQUEST
# ==========================================

@app.route(
    '/respond-exchange/<int:exchange_id>/<action>',
    methods=['POST']
)
@login_required
def respond_exchange(exchange_id, action):

    if action not in ['accepted', 'rejected']:
        flash("Invalid request action.")
        return redirect(url_for('incoming_exchanges'))

    new_status = 'Accepted' if action == 'accepted' else 'Rejected'

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT id, requester_id, receiver_id, status
            FROM exchanges
            WHERE id = %s
            """,
            (exchange_id,)
        )

        exchange = cursor.fetchone()

        if exchange is None:
            flash("Exchange request not found.")
            return redirect(url_for('incoming_exchanges'))

        if exchange['receiver_id'] != session['student_id']:
            flash("You are not allowed to respond to this request.")
            return redirect(url_for('incoming_exchanges'))

        if exchange['status'] != 'Pending':
            flash("This request has already been answered.")
            return redirect(url_for('incoming_exchanges'))

        cursor.execute(
            """
            UPDATE exchanges
            SET status = %s
            WHERE id = %s
            AND receiver_id = %s
            AND status = 'Pending'
            """,
            (new_status, exchange_id, session['student_id'])
        )

        if cursor.rowcount != 1:
            db.rollback()
            flash("This request could not be updated.")
            return redirect(url_for('incoming_exchanges'))

        message = (
            f"Your skill exchange request #{exchange_id} "
            f"has been {new_status.lower()}."
        )

        cursor.execute(
            """
            INSERT INTO notifications
            (student_id, exchange_id, message)
            VALUES (%s, %s, %s)
            """,
            (exchange['requester_id'], exchange_id, message)
        )

        db.commit()
        flash(f"Exchange request {new_status.lower()} successfully!")

        if new_status == 'Accepted':
            return redirect(url_for('chat', exchange_id=exchange_id))

        return redirect(url_for('incoming_exchanges'))

    except mysql.connector.Error as error:
        db.rollback()
        print("Exchange Response Error:", error)
        flash("Unable to respond to this request. Please try again.")
        return redirect(url_for('incoming_exchanges'))

    finally:
        cursor.close()
        db.close()


# ==========================================
# PRIVATE CHAT
# ==========================================

@app.route('/chat/<int:exchange_id>')
@login_required
def chat(exchange_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        # Check whether this student belongs to an accepted exchange
        cursor.execute(
            """
            SELECT
                e.id,
                e.requester_id,
                e.receiver_id,
                e.status,
                requester.name AS requester_name,
                receiver.name AS receiver_name
            FROM exchanges e
            JOIN students requester
                ON requester.id = e.requester_id
            JOIN students receiver
                ON receiver.id = e.receiver_id
            WHERE e.id = %s
            AND (e.requester_id = %s OR e.receiver_id = %s)
            AND e.status = 'Accepted'
            """,
            (
                exchange_id,
                session['student_id'],
                session['student_id']
            )
        )

        exchange = cursor.fetchone()

        if not exchange:
            flash("You are not allowed to access this chat.")
            return redirect(url_for('dashboard'))

        # Get the other student's name
        if exchange['requester_id'] == session['student_id']:
            other_student = exchange['receiver_name']
        else:
            other_student = exchange['requester_name']

        # Get previous messages
        cursor.execute(
            """
            SELECT
                chat_messages.id,
                chat_messages.sender_id,
                chat_messages.message,
                chat_messages.created_at,
                students.name AS sender_name
            FROM chat_messages
            JOIN students
                ON students.id = chat_messages.sender_id
            WHERE chat_messages.exchange_id = %s
            ORDER BY chat_messages.created_at ASC
            """,
            (exchange_id,)
        )

        messages = cursor.fetchall()

        return render_template(
            'chat.html',
            exchange=exchange,
            messages=messages,
            other_student=other_student
        )

    finally:
        cursor.close()
        db.close()

@app.route('/private-video-call/<int:exchange_id>')
@login_required
def private_video_call(exchange_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT
                e.id,
                CASE
                    WHEN e.requester_id = %s THEN receiver.name
                    ELSE requester.name
                END AS other_student
            FROM exchanges e
            JOIN students requester
                ON requester.id = e.requester_id
            LEFT JOIN students receiver
                ON receiver.id = e.receiver_id
            WHERE e.id = %s
              AND e.status = 'Accepted'
              AND (
                    e.requester_id = %s
                    OR e.receiver_id = %s
              )
        """, (
            session['student_id'],
            exchange_id,
            session['student_id'],
            session['student_id']
        ))

        exchange = cursor.fetchone()

        if not exchange:
            flash("You cannot access this video call.", "error")
            return redirect(url_for('my_exchanges'))

        return render_template(
            'video_call.html',
            exchange=exchange,
            other_student=exchange['other_student']
        )

    finally:
        cursor.close()
        db.close()

@app.route('/get-messages/<int:exchange_id>')
@login_required
def get_messages(exchange_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        # Check whether this is an accepted exchange
        cursor.execute("""
            SELECT id
            FROM exchanges
            WHERE id = %s
              AND status = 'Accepted'
              AND (
                    requester_id = %s
                    OR receiver_id = %s
              )
        """, (
            exchange_id,
            session['student_id'],
            session['student_id']
        ))

        exchange = cursor.fetchone()

        if not exchange:
            return jsonify({"error": "Access denied"}), 403

        # Fetch all messages in this conversation
        cursor.execute("""
            SELECT
                cm.id,
                cm.sender_id,
                cm.message,
                cm.created_at,
                s.name AS sender_name
            FROM chat_messages cm
            JOIN students s ON s.id = cm.sender_id
            WHERE cm.exchange_id = %s
            ORDER BY cm.id ASC
        """, (exchange_id,))

        messages = cursor.fetchall()

        for msg in messages:
            msg['created_at'] = str(msg['created_at'])

        return jsonify({"messages": messages})

    finally:
        cursor.close()
        db.close()

# ==========================================
# SEND PRIVATE CHAT MESSAGE
# ==========================================

@app.route(
    '/send-message/<int:exchange_id>',
    methods=['POST']
)
@login_required
def send_message(exchange_id):

    message = request.form.get('message', '').strip()

    if not message:
        return redirect(
            url_for('chat', exchange_id=exchange_id)
        )

    if len(message) > 5000:
        flash("Message is too long.")
        return redirect(
            url_for('chat', exchange_id=exchange_id)
        )

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        # Verify accepted exchange and student access
        cursor.execute(
            """
            SELECT id
            FROM exchanges
            WHERE id = %s
            AND status = 'Accepted'
            AND (
                requester_id = %s
                OR receiver_id = %s
            )
            """,
            (
                exchange_id,
                session['student_id'],
                session['student_id']
            )
        )

        exchange = cursor.fetchone()

        if not exchange:
            flash("You cannot send messages in this chat.")
            return redirect(url_for('dashboard'))

        cursor.execute(
            """
            INSERT INTO chat_messages
            (exchange_id, sender_id, message)
            VALUES (%s, %s, %s)
            """,
            (
                exchange_id,
                session['student_id'],
                message
            )
        )

        db.commit()

        return redirect(
            url_for('chat', exchange_id=exchange_id)
        )

    except mysql.connector.Error as error:
        db.rollback()
        print("Chat Message Error:", error)
        flash("Unable to send your message.")

        return redirect(
            url_for('chat', exchange_id=exchange_id)
        )

    finally:
        cursor.close()
        db.close()
# ==========================================
# NOTIFICATIONS PAGE
# ==========================================

@app.route('/notifications')
@login_required
def notifications():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT id, exchange_id, message, is_read, created_at
            FROM notifications
            WHERE student_id = %s
            ORDER BY created_at DESC
            """,
            (session['student_id'],)
        )

        notification_list = cursor.fetchall()

        return render_template(
            'notifications.html',
            notifications=notification_list
        )

    finally:
        cursor.close()
        db.close()


# ==========================================
# MARK ONE NOTIFICATION AS READ
# ==========================================

@app.route(
    '/mark-notification-read/<int:notification_id>',
    methods=['POST']
)
@login_required
def mark_notification_read(notification_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:
        cursor.execute(
            """
            UPDATE notifications
            SET is_read = TRUE
            WHERE id = %s AND student_id = %s
            """,
            (notification_id, session['student_id'])
        )

        db.commit()
        flash("Notification marked as read.")

    except mysql.connector.Error as error:
        db.rollback()
        print("Mark Notification Error:", error)
        flash("Unable to update notification.")

    finally:
        cursor.close()
        db.close()

    return redirect(url_for('notifications'))


# ==========================================
# DELETE ONE NOTIFICATION
# ==========================================

@app.route(
    '/delete-notification/<int:notification_id>',
    methods=['POST']
)
@login_required
def delete_notification(notification_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:
        cursor.execute(
            """
            DELETE FROM notifications
            WHERE id = %s AND student_id = %s
            """,
            (notification_id, session['student_id'])
        )

        db.commit()
        flash("Notification deleted successfully.")

    except mysql.connector.Error as error:
        db.rollback()
        print("Delete Notification Error:", error)
        flash("Unable to delete notification.")

    finally:
        cursor.close()
        db.close()

    return redirect(url_for('notifications'))


# ==========================================
# MARK ALL NOTIFICATIONS AS READ
# ==========================================

@app.route('/mark-all-notifications-read', methods=['POST'])
@login_required
def mark_all_notifications_read():

    db = get_db_connection()
    cursor = db.cursor()

    try:
        cursor.execute(
            """
            UPDATE notifications
            SET is_read = TRUE
            WHERE student_id = %s
            """,
            (session['student_id'],)
        )

        db.commit()
        flash("All notifications marked as read.")

    except mysql.connector.Error as error:
        db.rollback()
        print("Mark All Notifications Error:", error)
        flash("Unable to update notifications.")

    finally:
        cursor.close()
        db.close()

    return redirect(url_for('notifications'))


# ==========================================
# DELETE ALL NOTIFICATIONS
# ==========================================

@app.route('/delete-all-notifications', methods=['POST'])
@login_required
def delete_all_notifications():

    db = get_db_connection()
    cursor = db.cursor()

    try:
        cursor.execute(
            """
            DELETE FROM notifications
            WHERE student_id = %s
            """,
            (session['student_id'],)
        )

        db.commit()
        flash("All notifications deleted successfully.")

    except mysql.connector.Error as error:
        db.rollback()
        print("Delete All Notifications Error:", error)
        flash("Unable to delete notifications.")

    finally:
        cursor.close()
        db.close()

    return redirect(url_for('notifications'))


# ==========================================
# CHECK FOR NEW NOTIFICATIONS
# ==========================================

@app.route('/check-notifications')
@login_required
def check_notifications():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT id, message
            FROM notifications
            WHERE student_id = %s
            AND is_read = FALSE
            ORDER BY created_at ASC
            """,
            (session['student_id'],)
        )

        notification_list = cursor.fetchall()

        return jsonify(notifications=notification_list)

    finally:
        cursor.close()
        db.close()


# ==========================================
# LEARNING RESOURCES PAGE
# ==========================================

@app.route('/resources', methods=['GET', 'POST'])
@login_required
def resources():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        if request.method == 'POST':

            title = request.form.get('title', '').strip()
            description = request.form.get('description', '').strip()
            resource_type = request.form.get('resource_type', '').strip()
            file = request.files.get('file')

            if not title or not resource_type or not file or not file.filename:
                flash("Please complete all required resource fields.")
                return redirect(url_for('resources'))

            if not allowed_file(file.filename):
                flash("This file type is not allowed.")
                return redirect(url_for('resources'))

            filename = secure_filename(file.filename)

            unique_filename = (
                str(session['student_id']) + "_" +
                str(uuid.uuid4().hex) + "_" + filename
            )

            file_path = os.path.join(
                app.config['UPLOAD_FOLDER'],
                unique_filename
            )

            file.save(file_path)

            cursor.execute(
                """
                INSERT INTO resources
                (student_id, title, description, resource_type, file_name)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    session['student_id'],
                    title,
                    description,
                    resource_type,
                    unique_filename
                )
            )

            db.commit()
            flash("Resource uploaded successfully!")

            return redirect(url_for('resources'))

        cursor.execute(
            """
            SELECT resources.*, students.name AS student_name
            FROM resources
            JOIN students ON resources.student_id = students.id
            ORDER BY resources.created_at DESC
            """
        )

        resource_list = cursor.fetchall()

        return render_template(
            'resources.html',
            resources=resource_list
        )

    finally:
        cursor.close()
        db.close()


# ==========================================
# MY PROGRESS PAGE
# ==========================================

@app.route('/progress', methods=['GET', 'POST'])
@login_required
def progress():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        if request.method == 'POST':

            skill_name = request.form.get('skill_name', '').strip()
            status = request.form.get('status', '').strip()

            if not skill_name:
                flash("Please enter a skill name.")

            elif status not in ['In Progress', 'Completed']:
                flash("Please select a valid status.")

            else:
                cursor.execute(
                    """
                    INSERT INTO skill_progress
                    (student_id, skill_name, status)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                    status = VALUES(status),
                    updated_at = CURRENT_TIMESTAMP
                    """,
                    (session['student_id'], skill_name, status)
                )

                db.commit()
                flash("Your progress has been updated successfully!")

            return redirect(url_for('progress'))

        cursor.execute(
            """
            SELECT skill_name, status, created_at, updated_at
            FROM skill_progress
            WHERE student_id = %s
            ORDER BY updated_at DESC
            """,
            (session['student_id'],)
        )

        skills = cursor.fetchall()
        total_skills = len(skills)

        completed_count = sum(
            1 for skill in skills
            if skill['status'] == 'Completed'
        )

        in_progress_count = sum(
            1 for skill in skills
            if skill['status'] == 'In Progress'
        )

        progress_percent = (
            round(completed_count / total_skills * 100)
            if total_skills > 0 else 0
        )

        return render_template(
            'progress.html',
            skills=skills,
            total_skills=total_skills,
            completed_count=completed_count,
            in_progress_count=in_progress_count,
            progress_percent=progress_percent
        )

    except mysql.connector.Error as error:
        print("Progress Error:", error)
        flash("Unable to load your progress. Please try again.")
        return redirect(url_for('dashboard'))

    finally:
        cursor.close()
        db.close()


# ==========================================
# MY EXCHANGES PAGE
# ==========================================

@app.route('/my-exchanges')
@login_required
def my_exchanges():
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT
                e.id,
                e.offered_skill,
                e.wanted_skill,
                e.learning_method,
                e.description,
                e.status,
                e.created_at,

                CASE
                    WHEN e.requester_id = %s THEN receiver.name
                    ELSE requester.name
                END AS receiver_name,

                CASE
                    WHEN e.requester_id = %s THEN 'Sent'
                    ELSE 'Received'
                END AS exchange_direction

            FROM exchanges e

            JOIN students requester
                ON requester.id = e.requester_id

            LEFT JOIN students receiver
                ON receiver.id = e.receiver_id

            WHERE e.requester_id = %s
               OR e.receiver_id = %s

            ORDER BY e.created_at DESC
        """, (
            session['student_id'],
            session['student_id'],
            session['student_id'],
            session['student_id']
        ))

        exchanges = cursor.fetchall()

        return render_template(
            'my_exchanges.html',
            exchanges=exchanges
        )

    finally:
        cursor.close()
        db.close()

# ==========================================
# LOGOUT
# ==========================================

@app.route('/logout')
def logout():

    session.clear()

    return redirect(url_for('home'))


# ==========================================
# RUN SKILLSYNC
# ==========================================

if __name__ == '__main__':
    socketio.run(
        app,
        host="0.0.0.0",
        port=5000,
        debug=False,
        allow_unsafe_werkzeug=True
    )
