from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash

from storage import DuplicateEmail, create_storage


app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 65536
store = create_storage()


@app.errorhandler(Exception)
def http_error(error):
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    app.logger.exception('Request failed')
    return jsonify(error='Database error'), 500


@app.get('/health')
def health():
    store.health()
    return jsonify(service='users', status='ok')


@app.route('/users', methods=['GET', 'POST'])
@app.route('/users/<int:user_id>', methods=['GET', 'PUT', 'DELETE'])
def users(user_id=None):
    method = request.method
    if method in ('GET', 'HEAD'):
        if user_id is None:
            return jsonify(store.list())
        row = store.get(user_id)
        return jsonify(row) if row else (jsonify(error='User not found'), 404)

    if method == 'DELETE':
        if not store.delete(user_id):
            return jsonify(error='User not found'), 404
        return jsonify(deleted=True)

    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify(error='Expected a JSON object'), 400
    name, email, password = (data.get(key) for key in ('name', 'email', 'password'))
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        return jsonify(error='Invalid name'), 400
    if not isinstance(email, str) or len(email.strip()) > 254 or not app_email(email.strip()):
        return jsonify(error='Invalid email'), 400
    password_hash = None
    if method == 'POST' or 'password' in data:
        if not isinstance(password, str) or not 8 <= len(password) <= 256:
            return jsonify(error='Password must have 8 to 256 characters'), 400
        password_hash = generate_password_hash(password)

    try:
        row = store.save(user_id, name.strip(), email.strip().lower(), password_hash)
    except DuplicateEmail:
        return jsonify(error='Email already registered'), 409
    if row is None:
        return jsonify(error='User not found'), 404
    return jsonify(row), 201 if method == 'POST' else 200


def app_email(value):
    local, separator, domain = value.partition('@')
    return bool(separator and local and domain and '@' not in domain and not any(c.isspace() for c in value))
