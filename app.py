"""School portal: admissions, student/teacher/staff logins, fees, receipts, WhatsApp reminders.
Run:  pip install -r requirements.txt  &&  python app.py   (open http://localhost:5000)
Settings come from environment variables - see the bottom of this file for the list."""
import os, io, re, json, secrets, sqlite3, datetime, requests, qrcode
from functools import wraps
from flask import Flask, request, redirect, session, g, flash, abort, render_template, send_file, has_request_context, jsonify
from urllib.parse import quote
from werkzeug.security import generate_password_hash, check_password_hash
from apscheduler.schedulers.background import BackgroundScheduler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHOOL = os.getenv("SCHOOL_NAME", "Greenfield Public School")
UPI = os.getenv("UPI_ID", "school@upi")
SITE = os.getenv("SITE_URL", "http://localhost:5000")
PRINCIPAL = os.getenv("PRINCIPAL", "Principal")
DB = os.getenv("DB_FILE", os.path.join(BASE_DIR, "school.db"))
STREAMS = {"PCM with CS": "A", "PCM with PE": "B", "PCB": "C", "Commerce with Maths": "D", "Commerce without Maths": "E", "Humanities": "F"}

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(16))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=8 * 1024 * 1024)

# ---------- database ----------
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db
@app.teardown_appcontext
def close(_):
    d = g.pop("db", None)
    if d: d.close()
def q(sql, a=(), one=False):
    r = db().execute(sql, a).fetchall(); db().commit()
    return (r[0] if r else None) if one else r
def ins(sql, a):
    c = db().execute(sql, a); db().commit(); return c.lastrowid
now = lambda: datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

def log(action, cat="other"):
    who = session.get("uid", "system") if has_request_context() else "system"
    q("insert into audit(ts,actor,action,cat) values(?,?,?,?)", (now(), who, action, cat))

def init():
    with app.app_context():
        db().executescript("""
        create table if not exists users(uid text primary key,name text,role text,pw text,phone text,cls text);
        create table if not exists admissions(id integer primary key,student text,parent text,phone text,cls text,status text default 'pending',created text);
        create table if not exists fees(id integer primary key,uid text,title text,amount integer,paid integer default 0,due text);
        create table if not exists payments(id integer primary key,uid text,amount integer,mode text,txn text,ts text,by text);
        create table if not exists notices(id integer primary key,title text,body text,ts text);
        create table if not exists audit(id integer primary key,ts text,actor text,action text,cat text);
        create table if not exists tapps(id integer primary key,name text,phone text,qual text,classes text,status text default 'pending',created text);
        create table if not exists attendance(uid text,day text,status text,who text,primary key(uid,day));
        create table if not exists remarks(id integer primary key,uid text,body text,ts text,who text);
        create table if not exists salary(id integer primary key,uid text,month text,amount integer,ts text);
        create table if not exists claims(id integer primary key,uid text,amount integer,txn text,status text default 'pending',ts text);
        create table if not exists holidays(day text primary key,note text);
        create table if not exists orders(id integer primary key,buyer text,phone text,student_uid text,method text,address text,items text,total integer,status text default 'pending',ts text);""")
        if "cat" not in [c["name"] for c in db().execute("pragma table_info(audit)")]:  # upgrade an older database
            db().execute("alter table audit add column cat text"); db().commit()
            for c, w in (("login", "action='login'"), ("post", "action like 'Notice%'"),
                         ("fees", "action like '%fee%' or action like 'Payment%' or action like '%received Rs%'"),
                         ("admission", "action like '%admission%' or action like '%admitted%' or action like 'Teacher account%'")):
                db().execute(f"update audit set cat=? where cat is null and ({w})", (c,))
            db().commit()
        if "stream" not in [c["name"] for c in db().execute("pragma table_info(admissions)")]:
            db().execute("alter table admissions add column stream text"); db().commit()
        for col in ("place", "img", "target", "section"):
            if col not in [c["name"] for c in db().execute("pragma table_info(notices)")]:
                db().execute(f"alter table notices add column {col} text"); db().commit()
        for col in ("status", "until", "pw_plain"):
            if col not in [c["name"] for c in db().execute("pragma table_info(users)")]:
                db().execute(f"alter table users add column {col} text"); db().commit()
        if "sec" not in [c["name"] for c in db().execute("pragma table_info(users)")]:
            db().execute("alter table users add column sec text default 'A'"); db().commit()
        if not q("select 1 from users where role='staff'"):
            pw = os.getenv("ADMIN_PASSWORD") or secrets.token_urlsafe(8)
            q("insert into users(uid,name,role,pw,pw_plain) values('admin','School Office','staff',?,?)", (generate_password_hash(pw), pw))
            print(f"\n*** FIRST STAFF LOGIN -> ID: admin   Password: {pw}  (change ADMIN_PASSWORD in production) ***\n")
        for s in q("select uid,cls,sec from users where role='student' order by uid"):
            if not re.fullmatch(r"\d{6}", s["uid"] or ""):
                rename_student_uid(s["uid"], next_student_uid(s["cls"], s["sec"] or "A"))

# ---------- WhatsApp (Meta Cloud API) ----------
def phone_fmt(p):
    d = re.sub(r"\D", "", p or "")
    return "91" + d if len(d) == 10 else d
def wa(phone, text, cat="other"):
    """Sends a WhatsApp message. Outside a 24h chat window Meta only allows pre-approved TEMPLATES:
    for production, change 'type':'text' to a template payload once your templates are approved."""
    tok, pid, status = os.getenv("WA_TOKEN"), os.getenv("WA_PHONE_ID"), "not sent (no WA_TOKEN set, logged only)"
    if not tok: print(f"\n[WhatsApp not connected - message for {phone}]\n{text}\n")
    if tok and pid and phone:
        try:
            r = requests.post(f"https://graph.facebook.com/v20.0/{pid}/messages", timeout=10,
                headers={"Authorization": "Bearer " + tok},
                json={"messaging_product": "whatsapp", "to": phone, "type": "text", "text": {"body": text}})
            status = "delivered to WhatsApp" if r.ok else f"FAILED {r.status_code}"
        except Exception as e:
            status = f"FAILED {e}"
    log(f"WhatsApp to {phone}: {text[:70]}... [{status}]", cat)

def upi(uid, amt):
    return f"upi://pay?pa={UPI}&pn={SCHOOL.replace(' ', '%20')}&am={amt}&cu=INR&tn=Fees%20{uid}"

def remind():  # runs on the 10th of every month
    with app.app_context():
        rows = q("select u.uid,u.name,u.phone,sum(f.amount-f.paid) d from users u join fees f on f.uid=u.uid group by u.uid having d>0")
        for s in rows:
            wa(s["phone"], f"Fee reminder from {SCHOOL}: Rs {s['d']} is pending for {s['name']} ({s['uid']}). "
               f"Pay by UPI QR: {SITE}/pay  (log in with the student ID)", "fees")

# ---------- security helpers ----------
@app.before_request
def csrf():
    if "t" not in session: session["t"] = secrets.token_hex(16)
    if request.method == "POST" and request.form.get("t") != session["t"]: abort(400)
def need(*roles):
    def d(f):
        @wraps(f)
        def w(*a, **k):
            if session.get("role") not in roles: return redirect("/login")
            return f(*a, **k)
        return w
    return d

# ---------- public pages ----------
@app.route("/")
def home():
    return render_template("home.html", notices=q("select * from notices where coalesce(place,'home')='home' order by id desc limit 5"))

@app.route("/apply/student", methods=["GET", "POST"])
def apply():
    if request.method == "POST":
        f = request.form
        if not f.get("consent"):
            flash("Parent or guardian consent is required to submit the form."); return render_template("apply.html")
        ph = phone_fmt(f["phone"])
        st = f.get("stream") if f["cls"] == "11" else None
        if f["cls"] == "11" and st not in STREAMS:
            flash("Please choose a stream for Class 11."); return render_template("apply.html")
        i = ins("insert into admissions(student,parent,phone,cls,stream,created) values(?,?,?,?,?,?)", (f["student"].strip(), f["parent"].strip(), ph, f["cls"], st, now()))
        log(f"Admission form ADM{i:05d} received for {f['student']}", "admission")
        wa(ph, f"{SCHOOL}: we received the admission form for {f['student']}. Reference ADM{i:05d}. The office will confirm the admission here.", "admission")
        flash(f"Application received. Your reference number is ADM{i:05d}. A confirmation was sent on WhatsApp."); return redirect("/")
    return render_template("apply.html")

@app.route("/apply")
def apply_choose():
    return render_template("choose.html")

@app.route("/apply/teacher", methods=["GET", "POST"])
def apply_teacher():
    if request.method == "POST":
        f = request.form; ph = phone_fmt(f["phone"]); cl = ",".join(f.getlist("cls"))
        if not f.get("consent"):
            flash("Please tick the consent box."); return render_template("tapply.html")
        i = ins("insert into tapps(name,phone,qual,classes,created) values(?,?,?,?,?)", (f["name"].strip(), ph, f["qual"].strip(), cl, now()))
        log(f"Teacher application TA{i:04d} received from {f['name']}", "admission")
        wa(ph, f"{SCHOOL}: we received your teacher application. Reference TA{i:04d}.", "admission")
        flash(f"Application received. Your reference number is TA{i:04d}."); return redirect("/")
    return render_template("tapply.html")

@app.route("/results")
def results():
    return render_template("results.html", posts=q("select * from notices where place='results' order by id desc"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = q("select * from users where lower(uid)=lower(?)", (request.form["uid"].strip(),), True)
        if u and check_password_hash(u["pw"], request.form["pw"]) and not blocked(u):
            session.clear(); session.update(uid=u["uid"], role=u["role"], name=u["name"], t=secrets.token_hex(16))
            log("login", "login"); return redirect("/dash")
        flash("The ID or password is wrong, or the account is not available. Please contact the school office.")
    return render_template("login.html")
@app.route("/logout")
def logout():
    session.clear(); return redirect("/")
@app.route("/dash")
def dash():
    return redirect({"student": "/me", "teacher": "/teacher", "staff": "/staff"}.get(session.get("role"), "/login"))

# ---------- student ----------
@app.route("/me/fees")
@need("student")
def me_fees():
    u = session["uid"]
    due = q("select coalesce(sum(amount-paid),0) d from fees where uid=?", (u,), True)["d"]
    return render_template("student.html", fees=q("select * from fees where uid=? order by id", (u,)),
        pays=q("select * from payments where uid=? order by id desc", (u,)), due=due, me=q("select * from users where uid=?", (u,), True))
@app.route("/pay")
@need("student")
def pay():
    due = q("select coalesce(sum(amount-paid),0) d from fees where uid=?", (session["uid"],), True)["d"]
    return render_template("pay.html", due=due, link=upi(session["uid"], due))
@app.route("/qr.png")
@need("student")
def qr():
    due = q("select coalesce(sum(amount-paid),0) d from fees where uid=?", (session["uid"],), True)["d"]
    b = io.BytesIO(); qrcode.make(upi(session["uid"], due)).save(b, "PNG"); b.seek(0)
    return send_file(b, mimetype="image/png")
@app.route("/receipt/<int:i>")
@need("student", "staff")
def receipt(i):
    p = q("select * from payments where id=?", (i,), True) or abort(404)
    if session["role"] == "student" and p["uid"] != session["uid"]: abort(403)
    return render_template("receipt.html", p=p, no=f"RCP{p['ts'][:4]}{p['id']:05d}", s=q("select * from users where uid=?", (p["uid"],), True))

# ---------- staff ----------
@app.route("/staff")
@need("staff")
def staff():
    return render_template("staff.html",
        pend=q("select * from admissions where status='pending' order by id"), tapps=q("select * from tapps where status='pending' order by id"), teachers=q("select * from users where role='teacher' order by name"), claims=q("select c.*,u.name from claims c join users u on u.uid=c.uid where c.status='pending' order by c.id"),
        kids=q("select u.uid,u.name,u.cls,u.sec,coalesce(sum(f.amount-f.paid),0) due from users u left join fees f on f.uid=u.uid where u.role='student' group by u.uid order by u.cls,u.name"),
        notices=q("select * from notices order by id desc limit 5"), logs={c: q("select * from audit where cat=? order by id desc limit 40", (c,)) for c in ("fees", "admission", "post")},
        orders=q("select * from orders order by id desc limit 20"))

@app.post("/admit/<int:i>")
@need("staff")
def admit(i):
    a = q("select * from admissions where id=? and status='pending'", (i,), True) or abort(404)
    sec = STREAMS.get(a["stream"], "A")
    uid = next_student_uid(a["cls"], sec); pw = uid[-4:]
    q("insert into users(uid,name,role,pw,pw_plain,phone,cls,sec) values(?,?,?,?,?,?,?,?)", (uid, a["student"], "student", generate_password_hash(pw), pw, a["phone"], a["cls"], sec))
    q("update admissions set status='admitted' where id=?", (i,)); log(f"Admitted {a['student']} as {uid}", "admission")
    wa(a["phone"], f"Welcome to {SCHOOL}! {a['student']} is admitted to Class {a['cls']}, Section {sec}. Student ID: {uid}  Password: the last 4 digits of the Student ID  Log in: {SITE}/login", "admission")
    flash(f"Admitted. ID {uid} and password sent to the parent on WhatsApp."); return redirect("/staff")

@app.post("/teacher/new")
@need("staff")
def new_teacher():
    f = request.form; uid = f["uid"].strip(); pw = f["pw"].strip()
    if not uid or not pw or q("select 1 from users where lower(uid)=lower(?)", (uid,)):
        flash("The ID or password is empty, or that ID is already used. Choose a different teacher ID."); return redirect("/staff")
    q("insert into users(uid,name,role,pw,pw_plain,phone,cls,sec) values(?,?,?,?,?,?,?,?)", (uid, f["name"].strip(), "teacher", generate_password_hash(pw), pw, phone_fmt(f["phone"]), f["cls"], f["sec"]))
    log(f"Teacher account {uid} created for {f['name']}", "admission")
    wa(phone_fmt(f["phone"]), f"{SCHOOL} teacher login. ID: {uid}  Password: {pw}  {SITE}/login", "admission")
    flash(f"Teacher added. ID: {uid}. The login was sent on WhatsApp."); return redirect("/staff")

@app.post("/fee/new")
@need("staff")
def new_fee():
    f = request.form; t = f["target"].strip()
    ids = [t] if q("select 1 from users where uid=? and role='student'", (t,)) else [r["uid"] for r in q("select uid from users where role='student' and cls=?", (t,))]
    for uid in ids: q("insert into fees(uid,title,amount,due) values(?,?,?,?)", (uid, f["title"], int(f["amount"]), f["due"]))
    log(f"Fee '{f['title']}' Rs {f['amount']} added for {len(ids)} student(s) ({t})", "fees")
    flash(f"Fee added for {len(ids)} student(s)."); return redirect("/staff")

@app.post("/payment")
@need("staff")
def payment():
    f = request.form; uid, amt = f["uid"].strip(), int(f["amount"])
    s = q("select * from users where uid=? and role='student'", (uid,), True) or abort(404)
    rem = amt
    for fee in q("select * from fees where uid=? and amount>paid order by id", (uid,)):
        x = min(rem, fee["amount"] - fee["paid"]); q("update fees set paid=paid+? where id=?", (x, fee["id"])); rem -= x
        if rem <= 0: break
    i = ins("insert into payments(uid,amount,mode,txn,ts,by) values(?,?,?,?,?,?)", (uid, amt, f["mode"], f["txn"], now(), session["uid"]))
    log(f"Payment Rs {amt} ({f['mode']}) recorded for {uid}, receipt RCP{now()[:4]}{i:05d}", "fees")
    wa(s["phone"], f"{SCHOOL}: received Rs {amt} for {s['name']}. Receipt RCP{now()[:4]}{i:05d}: {SITE}/receipt/{i} (log in to view)", "fees")
    flash("Payment recorded and the receipt was sent to the parent."); return redirect(f"/receipt/{i}")

@app.post("/notice")
@need("staff")
def notice():
    f, img = request.form, ""
    up = request.files.get("img")
    if up and up.filename:
        ext = up.filename.rsplit(".", 1)[-1].lower()
        if ext not in ("jpg", "jpeg", "png", "webp", "gif"): flash("Upload a JPG, PNG, WEBP or GIF picture."); return redirect("/staff")
        img = secrets.token_hex(8) + "." + ext
        os.makedirs(os.path.join(app.static_folder, "uploads"), exist_ok=True); up.save(os.path.join(app.static_folder, "uploads", img))
    place = f.get("place") if f.get("place") in ("home", "results", "selected", "section", "teachers") else "home"
    who, secname = ",".join(f.getlist("who")), f.get("secname", "").strip()
    if (place == "selected" and not who) or (place == "section" and not secname):
        flash("Select at least one person, or type a section name, for that choice."); return redirect("/staff")
    q("insert into notices(title,body,ts,place,img,target,section) values(?,?,?,?,?,?,?)", (f["title"], f["body"], now(), place, img, who, secname))
    log(f"Post published ({place}{', ' + secname if secname else ''}): " + f["title"], "post"); return redirect("/staff")

# ---------- students: classes, sections, edit, remove ----------
def cnum(c):
    d = re.sub(r"\D", "", c or ""); return int(d) if d else 0
app.jinja_env.globals["cnum"] = cnum

def sec_num(sec):
    return {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6}.get((sec or "A").strip().upper(), 1)

def next_student_uid(cls_val, sec_val):
    cn = max(1, min(12, cnum(str(cls_val)) or 1))
    sn = sec_num(sec_val)
    prefix = f"{cn:02d}{sn:02d}"
    used = set()
    for tbl in ("users", "fees", "payments", "attendance", "remarks", "claims"):
        for r in q(f"select distinct uid from {tbl} where uid like ?", (prefix + "__",)):
            if re.fullmatch(r"\d{6}", r["uid"] or ""):
                used.add(int(r["uid"][4:]))
    num = 1
    while num in used and num < 99:
        num += 1
    return f"{prefix}{num:02d}"

def rename_student_uid(old_uid, new_uid):
    if old_uid == new_uid:
        return
    for tbl in ("users", "fees", "payments", "attendance", "remarks", "claims"):
        db().execute(f"update {tbl} set uid=? where uid=?", (new_uid, old_uid))
    for n in q("select id, target from notices where target is not null and target != ''"):
        parts = [new_uid if p == old_uid else p for p in n["target"].split(",")]
        db().execute("update notices set target=? where id=?", (",".join(parts), n["id"]))
    db().commit()

@app.route("/students")
@need("staff")
def students():
    kids = q("select cls from users where role='student'")
    return render_template("classes.html", counts={n: sum(1 for k in kids if cnum(k["cls"]) == n) for n in range(1, 13)})

@app.route("/students/<int:n>")
@need("staff")
def class_page(n):
    kids = [k for k in q("select cls,sec from users where role='student'") if cnum(k["cls"]) == n]
    tch = q("select name,cls,sec from users where role='teacher'")
    secs = {x: {"count": sum(1 for k in kids if (k["sec"] or "A") == x), "teacher": ", ".join(t["name"] for t in tch if t["cls"] == str(n) and t["sec"] == x)} for x in "ABCDEF"}
    return render_template("class.html", n=n, secs=secs)

@app.route("/students/<int:n>/<x>")
@need("staff")
def section_page(n, x):
    kids = [k for k in q("select u.*, coalesce((select sum(amount-paid) from fees where uid=u.uid),0) due from users u where role='student' order by name") if cnum(k["cls"]) == n and (k["sec"] or "A") == x]
    return render_template("section.html", n=n, x=x, kids=kids, open=request.args.get("open"))

@app.post("/students/bulk")
@need("staff")
def bulk():
    f = request.form; act = f["action"]; ids = f.getlist("uid")
    if not ids:
        flash("Select at least one student first."); return redirect(request.referrer or "/students")
    days = max(1, int(f.get("days") or 1)); until = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
    for uid in ids:
        s = q("select * from users where uid=? and role='student'", (uid,), True)
        if not s: continue
        if act == "suspend": q("update users set status='suspended', until=? where uid=?", (until, uid)); m = f"has been suspended for {days} day(s), until {until}"
        elif act == "rusticate": q("update users set status='rusticated' where uid=?", (uid,)); m = "has been rusticated from the school"
        elif act == "remove": q("update users set role='removed' where uid=?", (uid,)); m = "has been removed from the school rolls"
        elif act == "section" and f.get("newsec") in list("ABCDEF"):
            new_uid = next_student_uid(s["cls"], f["newsec"])
            rename_student_uid(uid, new_uid)
            q("update users set sec=? where uid=?", (f["newsec"], new_uid))
            m = f"has been moved to Section {f['newsec']} (New School ID: {new_uid})"
            uid = new_uid
        else: continue
        log(f"{s['name']} ({uid}) {m}", "admission"); wa(s["phone"], f"{SCHOOL}: {s['name']} {m}. Please contact the school office for details.", "admission")
    flash(f"Done for {len(ids)} student(s). The parents were informed on WhatsApp."); return redirect(request.referrer or "/students")

@app.post("/student/<uid>/reinstate")
@need("staff")
def reinstate(uid):
    q("update users set status=NULL, until=NULL where uid=? and role='student'", (uid,)); log(f"Reinstated {uid}", "admission")
    flash("Student reinstated."); return redirect(request.referrer or "/students")

@app.post("/student/<uid>/edit")
@need("staff")
def edit_student(uid):
    s = q("select * from users where uid=? and role='student'", (uid,), True) or abort(404)
    f = request.form
    new = {"Name": f["name"].strip(), "Class": str(cnum(f["cls"])), "Section": f["sec"], "Phone": phone_fmt(f["phone"])}
    old = {"Name": s["name"], "Class": str(cnum(s["cls"])), "Section": s["sec"] or "A", "Phone": s["phone"]}
    ch = [f"{k}: {old[k]} -> {new[k]}" for k in new if new[k] != old[k]]
    cur_uid = uid
    if new["Class"] != old["Class"] or new["Section"] != old["Section"]:
        cur_uid = next_student_uid(new["Class"], new["Section"])
        rename_student_uid(uid, cur_uid)
        ch.append(f"School ID: {uid} -> {cur_uid}")
    if ch:
        q("update users set name=?,cls=?,sec=?,phone=? where uid=?", (new["Name"], new["Class"], new["Section"], new["Phone"], cur_uid))
        log(f"Updated {cur_uid}: " + "; ".join(ch), "admission"); session["share"] = {"uid": cur_uid, "text": "; ".join(ch)}
    else: flash("Nothing was changed.")
    return redirect(f"/students/{cnum(new['Class'])}/{new['Section']}")

@app.post("/student/<uid>/remove")
@need("staff")
def remove_student(uid):
    s = q("select * from users where uid=? and role='student'", (uid,), True) or abort(404)
    q("update users set role='removed' where uid=?", (uid,))
    log(f"Removed {s['name']} ({uid}) from the school rolls", "admission")
    session["share"] = {"uid": uid, "text": "removed from the school rolls"}
    return redirect(f"/students/{cnum(s['cls'])}/{s['sec'] or 'A'}")

@app.post("/student/<uid>/reset")
@need("staff")
def reset_pw(uid):
    s = q("select * from users where uid=? and role='student'", (uid,), True) or abort(404)
    custom = request.form.get("pw", "").strip(); pw = custom or uid[-4:]
    q("update users set pw=?, pw_plain=? where uid=?", (generate_password_hash(pw), pw, uid)); log(f"Password reset for {uid}", "admission")
    wa(s["phone"], f"{SCHOOL}: login updated for {s['name']}. ID: {uid}  Password: {pw if custom else 'the last 4 digits of the Student ID'}  {SITE}/login", "admission")
    flash(f"Password reset. New password for {uid}: {pw}")
    return redirect(f"/students/{cnum(s['cls'])}/{s['sec'] or 'A'}?open={uid}")

@app.post("/share")
@need("staff")
def share():
    sh = session.pop("share", None)
    if sh and request.form.get("go"):
        u = q("select * from users where uid=?", (sh["uid"],), True)
        wa(u["phone"], f"{SCHOOL}: update for {u['name']} ({u['uid']}): {sh['text']}.", "admission")
        flash("The message with the changes was sent to the parent.")
    return redirect(request.referrer or "/staff")

@app.post("/reject/<int:i>")
@need("staff")
def reject(i):
    a = q("select * from admissions where id=? and status='pending'", (i,), True) or abort(404)
    q("update admissions set status='rejected' where id=?", (i,)); log(f"Rejected admission ADM{i:05d} for {a['student']}", "admission")
    wa(a["phone"], f"{SCHOOL}: we are sorry, the admission application ADM{i:05d} for {a['student']} could not be accepted. Please contact the school office.", "admission")
    flash("Application rejected. The parent was informed on WhatsApp."); return redirect("/staff")

@app.post("/tapp/<int:i>/<act>")
@need("staff")
def tapp(i, act):
    a = q("select * from tapps where id=? and status='pending'", (i,), True) or abort(404)
    if act == "approve":
        uid, pw = "T" + secrets.token_hex(2).upper(), secrets.token_urlsafe(6)
        q("insert into users(uid,name,role,pw,pw_plain,phone,cls) values(?,?,?,?,?,?,?)", (uid, a["name"], "teacher", generate_password_hash(pw), pw, a["phone"], a["classes"]))
        q("update tapps set status='approved' where id=?", (i,)); log(f"Teacher {a['name']} approved as {uid}", "admission")
        wa(a["phone"], f"{SCHOOL}: your teacher application is approved. ID: {uid}  Password: {pw}  {SITE}/login", "admission")
    else:
        q("update tapps set status='rejected' where id=?", (i,)); log(f"Rejected teacher application TA{i:04d}", "admission")
        wa(a["phone"], f"{SCHOOL}: we are sorry, your teacher application could not be accepted.", "admission")
    flash("Done. The applicant was informed on WhatsApp."); return redirect("/staff")

# ---------- student and teacher home, attendance, remarks, salary ----------
import calendar
AT = {"P": "#2e9e5b", "A": "#d64545", "M": "#f2c230", "H": "#b8c2d0"}
LBL = {"P": "Present", "A": "Absent", "M": "Medical leave", "H": "Holiday"}

@app.route("/me")
@need("student")
def me():
    return render_template("tiles.html", title=f"Welcome, {session['name']}", items=[
        ("Fees and dues", "See what is due and pay", "/me/fees"), ("Personal info", "Your details", "/profile"),
        ("Attendance", "Calendar and percentage", "/me/attendance"), ("Result", "School results and posts", "/me/results"),
        ("Class teacher remark", "Notes from your class teacher", "/me/remarks"), ("Receipts", "Your payment receipts", "/me/fees#rec")] + sections())

@app.route("/profile")
@need("student", "teacher")
def profile():
    return render_template("profile.html", u=q("select * from users where uid=?", (session["uid"],), True))

@app.route("/me/attendance")
@need("student")
def me_att():
    uid, today = session["uid"], datetime.date.today()
    y, mo = map(int, (request.args.get("m") or today.strftime("%Y-%m")).split("-"))
    rec = {r["day"]: r["status"] for r in q("select day,status from attendance where uid=? and day like ?", (uid, f"{y}-{mo:02d}-%"))}
    hol_rows = q("select day,note from holidays where day like ?", (f"{y}-{mo:02d}-%",))
    hol = {r["day"] for r in hol_rows}
    days_in_month = calendar.monthrange(y, mo)[1]
    working_days = [
        f"{y}-{mo:02d}-{d:02d}"
        for d in range(1, days_in_month + 1)
        if datetime.date(y, mo, d).weekday() != 6 and f"{y}-{mo:02d}-{d:02d}" not in hol
    ]
    wset = set(working_days)
    p = sum(1 for d, stv in rec.items() if d in wset and stv == "P")
    ab = sum(1 for d, stv in rec.items() if d in wset and stv == "A")
    m = sum(1 for d, stv in rec.items() if d in wset and stv == "M")
    w = len(working_days)
    st = dict(work=w, p=p, a=ab, m=m, pct=round(100 * p / w, 1) if w else 0)
    return render_template("att.html", y=y, mo=mo, name=calendar.month_name[mo], rec=rec, hol=hol, st=st, colors=AT,
        grouped_hol=group_holidays({r["day"]: r["note"] for r in hol_rows}),
        weeks=calendar.Calendar(6).monthdayscalendar(y, mo),
        prev=(datetime.date(y, mo, 1) - datetime.timedelta(days=1)).strftime("%Y-%m"),
        nxt=(datetime.date(y, mo, 28) + datetime.timedelta(days=7)).strftime("%Y-%m"))

@app.route("/me/remarks")
@need("student")
def me_remarks():
    return render_template("remarks.html", rows=q("select * from remarks where uid=? order by id desc", (session["uid"],)))

def my_class():  # the teacher and the students of her own class and section only
    t = q("select * from users where uid=?", (session["uid"],), True)
    if not re.fullmatch(r"\d{1,2}", t["cls"] or ""): return t, None
    return t, [k for k in q("select * from users where role='student' order by name") if cnum(k["cls"]) == int(t["cls"]) and (k["sec"] or "A") == (t["sec"] or "A")]

@app.route("/teacher")
@need("teacher")
def teacher():
    return render_template("tiles.html", title="Teacher desk", items=[("Salary", "Your salary records", "/teacher/salary"),
        ("Attendance", "Mark present or absent & update", "/teacher/attendance"), ("My class", "Students, parent contacts and remarks", "/teacher/class"),
        ("Student directory", "Search any student & parent contact", "/teacher/directory"), ("Personal info", "Your details", "/profile"),
        ("Holiday calendar", "School holidays", "/calendar"), ("Messages", "Posts and notices for teachers", "/teacher/messages")])

@app.route("/teacher/directory")
@need("teacher")
def teacher_directory():
    qt = request.args.get("q", "").strip()
    if qt:
        like = f"%{qt}%"
        rows = q("select uid,name,cls,sec,phone from users where role='student' and (lower(name) like lower(?) or lower(uid) like lower(?)) order by cls,sec,name limit 80", (like, like))
    else:
        rows = q("select uid,name,cls,sec,phone from users where role='student' order by cls,sec,name limit 80")
    return render_template("tdirectory.html", rows=rows, qtext=qt)

@app.route("/teacher/class")
@need("teacher")
def teacher_class():
    t, kids = my_class(); return render_template("tclass.html", t=t, kids=kids)

@app.route("/teacher/attendance")
@need("teacher")
def teacher_att():
    t, kids = my_class(); day = request.args.get("d") or datetime.date.today().isoformat()
    rec = {r["uid"]: r["status"] for r in q("select uid,status from attendance where day=?", (day,))}
    if q("select 1 from holidays where day=?", (day,)): rec = {k["uid"]: "H" for k in (kids or [])}
    return render_template("tatt.html", t=t, kids=kids, day=day, lbl=LBL, rec=rec)

@app.post("/teacher/attendance/update")
@need("teacher")
def teacher_att_update():
    f = request.form; day = f.get("day", "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day): abort(400)
    if day > datetime.date.today().isoformat():
        flash("You cannot mark attendance for a future date."); return redirect(f"/teacher/attendance?d={day}")
    if q("select 1 from holidays where day=?", (day,)):
        flash("This date is a school holiday."); return redirect(f"/teacher/attendance?d={day}")
    t, kids = my_class()
    if not kids: abort(403)
    updated = 0
    for k in kids:
        st = f.get(f"status_{k['uid']}")
        if st not in ("P", "A"): continue
        old = q("select status from attendance where uid=? and day=?", (k["uid"], day), True)
        if old and old["status"] in ("M", "H"): continue
        q("insert or replace into attendance(uid,day,status,who) values(?,?,?,?)", (k["uid"], day, st, session["uid"]))
        updated += 1
    log(f"Batch attendance updated for {updated} student(s) in Class {t['cls']}{t['sec'] or 'A'} on {day}")
    flash(f"Attendance updated for {updated} student(s) on {day}. Students can see it now.")
    return redirect(f"/teacher/attendance?d={day}")

@app.route("/teacher/salary")
@need("teacher")
def teacher_salary():
    return render_template("salary.html", rows=q("select * from salary where uid=? order by month desc,id desc", (session["uid"],)))

@app.post("/att/set")
@need("staff", "teacher")
def att_set():
    f = request.form; uid, day, st = f["uid"], f["day"], f["status"]
    if st not in LBL: abort(400)
    if day > datetime.date.today().isoformat():
        flash("You cannot mark attendance for a future date."); return redirect(request.referrer or "/dash")
    if session["role"] == "teacher":
        t, kids = my_class(); old = q("select status from attendance where uid=? and day=?", (uid, day), True)
        if st not in ("P", "A") or not kids or uid not in [k["uid"] for k in kids] or (old and old["status"] in ("M", "H")) or q("select 1 from holidays where day=?", (day,)): abort(403)
    q("insert or replace into attendance(uid,day,status,who) values(?,?,?,?)", (uid, day, st, session["uid"]))
    log(f"Attendance {LBL[st]} for {uid} on {day}"); return redirect(request.referrer or "/dash")

@app.post("/remark")
@need("teacher")
def remark():
    t, kids = my_class(); uid = request.form["uid"]
    if not kids or uid not in [k["uid"] for k in kids]: abort(403)
    q("insert into remarks(uid,body,ts,who) values(?,?,?,?)", (uid, request.form["body"].strip(), now(), t["name"]))
    flash("Remark saved. The student can see it now."); return redirect("/teacher/class")

@app.post("/salary")
@need("staff")
def salary():
    f = request.form
    if not q("select 1 from users where uid=? and role='teacher'", (f["uid"].strip(),)): abort(404)
    q("insert into salary(uid,month,amount,ts) values(?,?,?,?)", (f["uid"].strip(), f["month"], int(f["amount"]), now()))
    log(f"Salary Rs {f['amount']} recorded for {f['uid']} ({f['month']})"); flash("Salary recorded."); return redirect("/staff")

@app.post("/teacher/assign")
@need("staff")
def assign():
    f = request.form
    q("update users set cls=?,sec=? where uid=? and role='teacher'", (f["cls"], f["sec"], f["uid"]))
    if f.get("pw", "").strip():
        npw = f["pw"].strip()
        q("update users set pw=?, pw_plain=? where uid=?", (generate_password_hash(npw), npw, f["uid"]))
    log(f"Class teacher set: {f['uid']} -> Class {f['cls']} {f['sec']}"); flash("Class teacher updated."); return redirect("/staff")

@app.post("/teacher/<uid>/edit")
@need("staff")
def edit_teacher(uid):
    t = q("select * from users where uid=? and role='teacher'", (uid,), True) or abort(404)
    f = request.form
    name = f["name"].strip()
    phone = phone_fmt(f["phone"])
    cls = f.get("cls", "").strip()
    sec = f.get("sec", "").strip()
    npw = f.get("pw", "").strip()
    q("update users set name=?,phone=?,cls=?,sec=? where uid=?", (name, phone, cls, sec, uid))
    if npw:
        q("update users set pw=?, pw_plain=? where uid=?", (generate_password_hash(npw), npw, uid))
    log(f"Updated teacher {uid} ({name})", "admission")
    flash(f"Teacher {name} updated." + (f" Password set to: {npw}" if npw else ""))
    return redirect("/teachers")

@app.post("/teacher/<uid>/remove")
@need("staff")
def remove_teacher(uid):
    t = q("select * from users where uid=? and role='teacher'", (uid,), True) or abort(404)
    q("update users set role='removed' where uid=?", (uid,))
    log(f"Removed teacher {t['name']} ({uid})", "admission")
    flash(f"Teacher {t['name']} removed.")
    return redirect("/teachers")

# ---------- holidays, people search, section posts, fee claims ----------
def blocked(u):
    return u["status"] == "rusticated" or (u["status"] == "suspended" and (u["until"] or "") >= datetime.date.today().isoformat())

def sections():
    return [(r["section"], "Posts from the school", "/section?n=" + quote(r["section"])) for r in q("select distinct section from notices where place='section' and section != ''")]

@app.route("/people")
@need("staff", "teacher")
def people():
    qt = request.args.get("q", "").strip()
    role_f = request.args.get("role", "").strip()
    like = f"%{qt}%"
    if session.get("role") == "teacher" or role_f == "student":
        rows = q("select uid,name,role,cls,sec,phone from users where role='student' and (lower(name) like lower(?) or lower(uid) like lower(?)) order by name limit 20", (like, like))
    elif role_f == "teacher":
        rows = q("select uid,name,role,cls,sec,phone from users where role='teacher' and (lower(name) like lower(?) or lower(uid) like lower(?)) order by name limit 20", (like, like))
    else:
        rows = q("select uid,name,role,cls,sec,phone from users where role in ('student','teacher') and (lower(name) like lower(?) or lower(uid) like lower(?)) order by name limit 20", (like, like))
    return jsonify([dict(r) for r in rows])

@app.route("/me/results")
@need("student")
def me_results():
    return render_template("results.html", title="Result", posts=q("select * from notices where place='results' or (place='selected' and (',' || target || ',') like ?) order by id desc", (f"%,{session['uid']},%",)))

@app.route("/teacher/messages")
@need("teacher")
def teacher_messages():
    return render_template("results.html", title="Messages & Teacher Notices", posts=q("select * from notices where place='teachers' or (place='selected' and (',' || target || ',') like ?) order by id desc", (f"%,{session['uid']},%",)))

@app.route("/section")
@need("student", "teacher", "staff")
def section_posts():
    n = request.args.get("n", "")
    return render_template("results.html", title=n, posts=q("select * from notices where place='section' and section=? order by id desc", (n,)))

def group_holidays(hol_dict):
    items = sorted((d, (note or "").strip()) for d, note in hol_dict.items())
    groups = []
    for d_str, note in items:
        dt = datetime.date.fromisoformat(d_str)
        if groups and groups[-1]["note"] == note and (dt - groups[-1]["end"]).days == 1:
            groups[-1]["end"] = dt
        else:
            groups.append({"start": dt, "end": dt, "note": note})
    out = []
    for g_item in groups:
        s, e = g_item["start"], g_item["end"]
        if s == e:
            rng = f"{s.day} {calendar.month_abbr[s.month]} {s.year}"
            short = f"{s.day}"
        elif s.month == e.month and s.year == e.year:
            rng = f"{s.day}\u2013{e.day} {calendar.month_abbr[s.month]} {s.year}"
            short = f"{s.day}-{e.day}"
        else:
            rng = f"{s.day} {calendar.month_abbr[s.month]} \u2013 {e.day} {calendar.month_abbr[e.month]} {e.year}"
            short = rng
        out.append({"range": rng, "short": short, "note": g_item["note"] or "School Holiday"})
    return out

@app.route("/calendar")
@need("staff", "teacher")
def calendar_page():
    today = datetime.date.today()
    y, mo = map(int, (request.args.get("m") or today.strftime("%Y-%m")).split("-"))
    hol_dict = {r["day"]: r["note"] for r in q("select * from holidays where day like ?", (f"{y}-{mo:02d}-%",))}
    return render_template("cal.html", y=y, mo=mo, name=calendar.month_name[mo], weeks=calendar.Calendar(6).monthdayscalendar(y, mo),
        hol=hol_dict, grouped_hol=group_holidays(hol_dict),
        prev=(datetime.date(y, mo, 1) - datetime.timedelta(days=1)).strftime("%Y-%m"), nxt=(datetime.date(y, mo, 28) + datetime.timedelta(days=7)).strftime("%Y-%m"))

@app.post("/holidays")
@need("staff")
def holidays():
    f = request.form; days = [d for d in f.getlist("d") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
    sd, ed = f.get("start_day", "").strip(), f.get("end_day", "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd):
        s_dt = datetime.date.fromisoformat(sd)
        e_dt = datetime.date.fromisoformat(ed) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ed) else s_dt
        if e_dt < s_dt: s_dt, e_dt = e_dt, s_dt
        cur = s_dt
        while cur <= e_dt and (cur - s_dt).days <= 90:
            if cur.isoformat() not in days: days.append(cur.isoformat())
            cur += datetime.timedelta(days=1)
    if not days:
        flash("Click one or more dates, or pick a From–To date range first."); return redirect(request.referrer or "/calendar")
    for d in days:
        if f["action"] == "add": q("insert or replace into holidays(day,note) values(?,?)", (d, f.get("note", "").strip()))
        else: q("delete from holidays where day=?", (d,))
    log(("Holiday set: " if f["action"] == "add" else "Holiday removed: ") + ", ".join(sorted(days)))
    flash("Holidays updated for all students and teachers."); return redirect(request.referrer or "/calendar")

# ---------- school store ----------
STORE_CATALOG = [
    {"id": "bookset", "cat": "books", "tag": "Curriculum", "badge_color": "blue", "name": "Complete Class Book Set",
     "desc": "Official NCERT & school-prescribed textbooks and workbooks bundled for the full academic session.",
     "variant_label": "Select Class / Stream",
     "variants": [
         {"label": f"Class {c} Complete Book Set", "price": 1350 + c * 90} for c in range(1, 11)
     ] + [
         {"label": "Class 11 — PCM / PCB Science Set", "price": 2550},
         {"label": "Class 11 — Commerce / Humanities Set", "price": 2350},
         {"label": "Class 12 — PCM / PCB Science Set", "price": 2650},
         {"label": "Class 12 — Commerce / Humanities Set", "price": 2450},
     ]},
    {"id": "uniform", "cat": "apparel", "tag": "Apparel", "badge_color": "blue", "name": "School Uniform Set",
     "desc": "Breathable tailored shirt/trouser or skirt with embroidered school crest. Available in all standard sizes.",
     "variant_label": "Select Size & Season",
     "variants": [
         {"label": f"Summer Set — Size {sz}", "price": 1250} for sz in ("XS (26)", "S (28)", "M (32)", "L (36)", "XL (40)", "XXL (42)")
     ] + [
         {"label": f"Winter Blazer Set — Size {sz}", "price": 2250} for sz in ("XS (26)", "S (28)", "M (32)", "L (36)", "XL (40)", "XXL (42)")
     ]},
    {"id": "shoes", "cat": "apparel", "tag": "Footwear", "badge_color": "amber", "name": "Official School Shoes",
     "desc": "Cushioned, non-marking black formal school shoes engineered for all-day campus comfort.",
     "variant_label": "Select Shoe Size",
     "variants": [{"label": f"Black Formal — Size UK {n}", "price": 890} for n in range(1, 11)]},
    {"id": "lunchbox", "cat": "essentials", "tag": "Daily Essential", "badge_color": "green", "name": "Insulated Lunch Box",
     "desc": "Leak-proof stainless steel bento lunch box with insulated carry pouch.",
     "variant_label": "Select Capacity",
     "variants": [{"label": "3-Compartment Steel (700 ml)", "price": 540}, {"label": "4-Compartment Pro (1000 ml)", "price": 680}]},
    {"id": "bottle", "cat": "essentials", "tag": "Daily Essential", "badge_color": "green", "name": "Vacuum Steel Water Bottle",
     "desc": "Double-walled BPA-free stainless steel bottle that keeps water cold for 18 hours.",
     "variant_label": "Select Size",
     "variants": [{"label": "750 ml (Midnight Blue)", "price": 450}, {"label": "1000 ml (Silver Crest)", "price": 550}]},
    {"id": "notebooks", "cat": "essentials", "tag": "Stationery", "badge_color": "blue", "name": "School Notebooks Pack (Set of 12)",
     "desc": "Thick 70 GSM bright-white ruled, single-line & graph notebooks with school cover.",
     "variant_label": "Select Pack Type",
     "variants": [{"label": "Primary Single/Four-Line (12 pcs)", "price": 480}, {"label": "Middle & Senior Registers (12 pcs)", "price": 640}]},
    {"id": "pens", "cat": "essentials", "tag": "Stationery", "badge_color": "amber", "name": "Pens & Geometry Stationery Kit",
     "desc": "Smooth-flow blue & black pens bundled with a precision metal geometry box.",
     "variant_label": "Select Kit",
     "variants": [{"label": "10 Gel Pens + Geometry Box", "price": 260}, {"label": "Exam Fountain & Ballpoint Kit", "price": 340}]},
]

@app.route("/store")
def store():
    return render_template("store.html", catalog=STORE_CATALOG)

@app.post("/store/order")
def store_order():
    f = request.form
    try:
        raw_items = json.loads(f.get("items_json") or "[]")
    except Exception:
        raw_items = []
    if not raw_items:
        flash("Your bag is empty."); return redirect("/store")
    price_lookup = {(c["id"], v["label"]): (c["name"], v["price"]) for c in STORE_CATALOG for v in c["variants"]}
    clean_items, total = [], 0
    for it in raw_items:
        key = (it.get("id"), it.get("variant"))
        if key not in price_lookup: continue
        qty = max(1, min(20, int(it.get("qty") or 1)))
        cname, price = price_lookup[key]
        clean_items.append(f"{cname} ({key[1]}) x{qty} = Rs {price * qty}")
        total += price * qty
    if not clean_items:
        flash("No valid store items selected."); return redirect("/store")
    method = "Home Delivery" if f.get("method") == "Home Delivery" else "School Book Shop Pickup"
    address = f.get("address", "").strip()
    if method == "Home Delivery" and not address:
        flash("Please enter a delivery address for Home Delivery."); return redirect("/store")
    buyer = f.get("buyer", "").strip() or "Parent"
    phone = phone_fmt(f.get("phone", ""))
    suid = f.get("student_uid", "").strip()
    oid = ins("insert into orders(buyer,phone,student_uid,method,address,items,total,ts) values(?,?,?,?,?,?,?,?)",
              (buyer, phone, suid, method, address, "\n".join(clean_items), total, now()))
    log(f"Store order ORD{oid:05d} (Rs {total}, {method}) by {buyer}", "fees")
    wa(phone, f"{SCHOOL} Store: Order ORD{oid:05d} confirmed! Total: Rs {total}. Method: {method}.", "fees")
    flash(f"Order ORD{oid:05d} placed (₹{total}) via {method}. Confirmation sent on WhatsApp!")
    return redirect("/store")

@app.post("/order/<int:i>/<act>")
@need("staff")
def order_status(i, act):
    st = "delivered" if act == "done" else "ready"
    q("update orders set status=? where id=?", (st, i))
    flash(f"Store order ORD{i:05d} marked {st}.")
    return redirect("/staff")

@app.post("/pay/claim")
@need("student")
def pay_claim():
    f = request.form
    q("insert into claims(uid,amount,txn,ts) values(?,?,?,?)", (session["uid"], int(f["amount"]), f["txn"].strip(), now()))
    log(f"Payment Rs {f['amount']} reported by {session['uid']} (ref {f['txn']})", "fees")
    flash("Thank you. The school office will confirm your payment and the receipt will come on WhatsApp."); return redirect("/me/fees")

@app.post("/claim/<int:i>/<act>")
@need("staff")
def claim(i, act):
    c = q("select * from claims where id=? and status='pending'", (i,), True) or abort(404)
    s = q("select * from users where uid=?", (c["uid"],), True)
    if act == "confirm":
        rem = c["amount"]
        for fee in q("select * from fees where uid=? and amount>paid order by id", (c["uid"],)):
            x = min(rem, fee["amount"] - fee["paid"]); q("update fees set paid=paid+? where id=?", (x, fee["id"])); rem -= x
            if rem <= 0: break
        pid = ins("insert into payments(uid,amount,mode,txn,ts,by) values(?,?,?,?,?,?)", (c["uid"], c["amount"], "UPI", c["txn"], now(), session["uid"]))
        q("update claims set status='confirmed' where id=?", (i,)); log(f"Payment Rs {c['amount']} confirmed for {c['uid']}, receipt RCP{now()[:4]}{pid:05d}", "fees")
        wa(s["phone"], f"{SCHOOL}: received Rs {c['amount']} for {s['name']}. Receipt RCP{now()[:4]}{pid:05d}: {SITE}/receipt/{pid} (log in to view)", "fees")
    else:
        q("update claims set status='rejected' where id=?", (i,)); log(f"Payment claim {i} rejected", "fees")
        wa(s["phone"], f"{SCHOOL}: we could not find your payment of Rs {c['amount']} (ref {c['txn']}). Please contact the school office.", "fees")
    flash("Done. The parent was informed on WhatsApp."); return redirect("/staff")

@app.route("/teachers")
@need("staff")
def teachers_page():
    return render_template("teachers.html", rows=q("select * from users where role='teacher' order by name"))

# ---------- templates (loaded from templates/) ----------
app.jinja_env.globals.update(school=SCHOOL, principal=PRINCIPAL, STREAMS=STREAMS, streams={v: k for k, v in STREAMS.items()})

if __name__ == "__main__":
    init()
    sch = BackgroundScheduler(timezone="Asia/Kolkata")
    sch.add_job(remind, "cron", day=10, hour=9)
    sch.start()
    app.run(debug=False, port=int(os.getenv("PORT", 5000)))

# Environment variables: SCHOOL_NAME, UPI_ID, SITE_URL, PRINCIPAL, SECRET_KEY, ADMIN_PASSWORD,
# WA_TOKEN and WA_PHONE_ID (WhatsApp Cloud API), DB_FILE, PORT.
# Optional: put the principal's signature image at static/signature.png to show it on receipts.
