import os
import random
import string
from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=BASE_DIR,
    static_folder=BASE_DIR,
    static_url_path=""
)

MAX_CLONE_ACCOUNTS = 700
accounts_db = {}
clone_logs = []

SIREN_CARS_CATALOG = [
    {"model": "Dodge Charger SRT", "sirens": True, "siren_type": "Policia Azul/Rojo"},
    {"model": "Ford Crown Victoria Interceptor", "sirens": True, "siren_type": "Policia Clasica"},
    {"model": "Chevrolet Tahoe PPV", "sirens": True, "siren_type": "Patrulla Urbana"},
    {"model": "Ram 1500 TRX Responder", "sirens": True, "siren_type": "Emergencia Pesada"},
    {"model": "Ford F-150 Raptor Rescue", "sirens": True, "siren_type": "Rescate Todo Terreno"},
    {"model": "BMW M5 Pursuit", "sirens": True, "siren_type": "Interceptor Alta Velocidad"},
    {"model": "Mercedes-AMG G63 Command", "sirens": True, "siren_type": "Escolta VIP"},
    {"model": "Toyota Land Cruiser Patrol", "sirens": True, "siren_type": "Operaciones Especiales"},
    {"model": "Chevrolet Camaro ZL1 Highway", "sirens": True, "siren_type": "Carretera Azul/Blanco"},
    {"model": "Ford Mustang GT Sheriff", "sirens": True, "siren_type": "Sheriff Estrobo"},
]


def generate_random_email(index: int, domain: str = "gmail.com") -> str:
    prefix = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return f"{prefix}_{index + 1}@{domain}"


def generate_random_game_id() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=8))


def ensure_account(email: str, password: str = "123456") -> dict:
    clean_email = (email or "").strip().lower()
    if not clean_email:
        clean_email = generate_random_email(len(accounts_db))
    if clean_email not in accounts_db:
        accounts_db[clean_email] = {
            "email": clean_email,
            "password": password,
            "game_id": generate_random_game_id(),
            "display_name": "THEMOY",
            "coins": 0,
            "cash": 0,
            "king_rank": False,
            "unlocked": {
                "houses": False,
                "paid_engine": False,
                "smoke": False,
                "levels": False,
            },
            "cars": [],
        }
    return accounts_db[clean_email]


@app.route("/", methods=["GET"])
def home():
    html_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(html_path):
        return send_from_directory(BASE_DIR, "index.html")
    return jsonify({"status": "ok", "service": "BULL CLONE v4"}), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/api/accounts", methods=["GET"])
def list_accounts():
    return jsonify({
        "total_accounts": len(accounts_db),
        "accounts": list(accounts_db.values()),
    }), 200


@app.route("/api/bull-clone", methods=["POST"])
def bull_clone():
    data = request.get_json(silent=True) or {}
    password = (data.get("password") or "").strip()
    domain = (data.get("domain") or "gmail.com").strip().lstrip("@")
    try:
        count = int(data.get("count", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "Cantidad invalida."}), 400

    if not password:
        return jsonify({"error": "Debes escribir una contrasena fija."}), 400
    if count < 1 or count > MAX_CLONE_ACCOUNTS:
        return jsonify({"error": f"La cantidad debe ser entre 1 y {MAX_CLONE_ACCOUNTS}."}), 400

    created = []
    for i in range(count):
        email = generate_random_email(len(accounts_db) + i, domain)
        acc = ensure_account(email, password)
        created.append({
            "email": acc["email"],
            "password": acc["password"],
            "game_id": acc["game_id"],
        })

    clone_logs.append({"created": len(created), "domain": domain})
    return jsonify({
        "status": "success",
        "created_count": len(created),
        "total_accounts": len(accounts_db),
        "max_limit": MAX_CLONE_ACCOUNTS,
        "accounts": created,
    }), 200


@app.route("/api/update-account", methods=["POST"])
def update_account():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "Indica el correo de la cuenta objetivo."}), 400

    acc = ensure_account(email)
    action = (data.get("action") or "").strip()

    try:
        amount = int(data.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0

    if action == "add_coins":
        if amount <= 0:
            return jsonify({"error": "Ingresa una cantidad positiva de monedas."}), 400
        acc["coins"] += amount
        msg = f"+{amount} monedas agregadas a {acc['email']} (Total: {acc['coins']})."

    elif action == "add_money":
        if amount <= 0:
            return jsonify({"error": "Ingresa una cantidad positiva de dinero."}), 400
        acc["cash"] += amount
        msg = f"+${amount:,} agregados a {acc['email']} (Total: ${acc['cash']:,})."

    elif action in ("unlock_houses", "unlock_paid_engine", "unlock_smoke", "pass_levels"):
        key_map = {
            "unlock_houses": "houses",
            "unlock_paid_engine": "paid_engine",
            "unlock_smoke": "smoke",
            "pass_levels": "levels",
        }
        acc["unlocked"][key_map[action]] = True
        msg = f"Funcion '{action}' activada en {acc['email']}."

    elif action == "king_rank":
        acc["king_rank"] = True
        msg = f"Rango King activado en {acc['email']}."

    elif action == "change_credentials":
        new_email = (data.get("new_email") or "").strip().lower()
        new_password = (data.get("new_password") or "").strip()
        if not new_email or not new_password:
            return jsonify({"error": "Debes indicar nuevo correo y nueva contrasena."}), 400
        accounts_db.pop(email, None)
        acc["email"] = new_email
        acc["password"] = new_password
        accounts_db[new_email] = acc
        msg = f"Credenciales actualizadas a {new_email}."

    elif action == "color_name":
        hex_color = (data.get("hex_color") or "#00FFAA").strip()
        raw_name = (data.get("player_name") or acc["display_name"]).strip()
        if not hex_color.startswith("#"):
            hex_color = "#" + hex_color
        acc["display_name"] = f"[{hex_color}]{raw_name}"
        msg = f"Nombre con color aplicado: {acc['display_name']}"

    elif action == "change_id":
        new_id = (data.get("new_id") or "").strip()
        if not new_id:
            return jsonify({"error": "Ingresa el nuevo ID."}), 400
        acc["game_id"] = new_id
        msg = f"ID actualizado a {new_id} en {acc['email']}."

    elif action == "inject_siren_car":
        custom_siren_type = (data.get("siren_type") or "").strip()
        injected_batch = []
        for idx, base_car in enumerate(SIREN_CARS_CATALOG):
            car_entry = {
                "slot": len(acc["cars"]) + idx + 1,
                "model": base_car["model"],
                "sirens": True,
                "siren_type": custom_siren_type if custom_siren_type else base_car["siren_type"],
            }
            acc["cars"].append(car_entry)
            injected_batch.append(car_entry)

        msg = (
            f"Se inyectaron {len(injected_batch)} carros con sirenas en {acc['email']} "
            f"(Total en garaje: {len(acc['cars'])})."
        )

    else:
        return jsonify({"error": "Accion no reconocida."}), 400

    return jsonify({
        "status": "success",
        "message": msg,
        "account": acc,
    }), 200


@app.route("/api/transfer-car", methods=["POST"])
def transfer_car():
    data = request.get_json(silent=True) or {}
    source_email = (data.get("source_email") or "").strip().lower()
    target_email = (data.get("target_email") or "").strip().lower()
    car_index_raw = data.get("car_index", 0)

    if not source_email or not target_email:
        return jsonify({"error": "Indica cuenta origen y cuenta destino."}), 400
    if source_email == target_email:
        return jsonify({"error": "La cuenta origen y destino deben ser distintas."}), 400

    src_acc = ensure_account(source_email)
    dst_acc = ensure_account(target_email)

    if not src_acc["cars"]:
        src_acc["cars"].append({
            "slot": 1,
            "model": "TRX Custom",
            "sirens": False,
            "siren_type": "Ninguna",
        })

    try:
        idx = int(car_index_raw)
    except (TypeError, ValueError):
        idx = 0

    if idx < 0 or idx >= len(src_acc["cars"]):
        idx = 0

    transferred_car = src_acc["cars"].pop(idx)
    transferred_car["slot"] = len(dst_acc["cars"]) + 1
    dst_acc["cars"].append(transferred_car)

    return jsonify({
        "status": "success",
        "message": f"Carro '{transferred_car['model']}' transferido de {source_email} a {target_email}.",
        "transferred_car": transferred_car,
        "source_account": src_acc,
        "target_account": dst_acc,
    }), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
