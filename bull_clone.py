import os
import random
import string
from flask import Flask, jsonify, render_template, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=BASE_DIR,
    static_folder=BASE_DIR,
    static_url_path=""
)

MAX_ACCOUNTS = 700
generated_accounts = []


def generate_random_email(index: int, domain: str = "gmail.com") -> str:
    prefix = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return f"{prefix}_{index + 1}@{domain}"


@app.route("/", methods=["GET"])
def home():
    html_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(html_path):
        return send_from_directory(BASE_DIR, "index.html")
    return jsonify({
        "status": "ok",
        "service": "BULL CLONE",
        "max_accounts": MAX_ACCOUNTS
    }), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/api/clone", methods=["POST"])
def clone_accounts():
    data = request.get_json(silent=True) or {}
    password = (data.get("password") or "").strip()
    domain = (data.get("domain") or "gmail.com").strip().lstrip("@")

    try:
        count = int(data.get("count", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "La cantidad de cuentas debe ser un número válido."}), 400

    if not password:
        return jsonify({"error": "Debes ingresar una contraseña fija."}), 400

    if count < 1 or count > MAX_ACCOUNTS:
        return jsonify({
            "error": f"La cantidad debe estar entre 1 y {MAX_ACCOUNTS} cuentas."
        }), 400

    batch = []
    for i in range(count):
        account = {
            "id": len(generated_accounts) + 1,
            "email": generate_random_email(len(generated_accounts) + i, domain),
            "password": password
        }
        batch.append(account)

    generated_accounts.extend(batch)

    return jsonify({
        "status": "success",
        "created_count": len(batch),
        "total_stored": len(generated_accounts),
        "max_accounts": MAX_ACCOUNTS,
        "accounts": batch
    }), 200


@app.route("/api/accounts", methods=["GET"])
def list_accounts():
    return jsonify({
        "total_stored": len(generated_accounts),
        "max_accounts": MAX_ACCOUNTS,
        "accounts": generated_accounts
    }), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
