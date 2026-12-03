import os
import sqlite3
from contextlib import closing
from pathlib import Path


class DuplicateEmail(Exception):
    pass


PUBLIC = 'id, name, email'


class SqliteUsers:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL
            )''')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def health(self):
        with closing(self.connect()) as db:
            db.execute('SELECT id FROM users LIMIT 1').fetchone()

    def list(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(f'SELECT {PUBLIC} FROM users ORDER BY id')]

    def get(self, user_id):
        with closing(self.connect()) as db:
            return self._get(db, user_id)

    def _get(self, db, user_id):
        row = db.execute(f'SELECT {PUBLIC} FROM users WHERE id = ?', (user_id,)).fetchone()
        return dict(row) if row else None

    def save(self, user_id, name, email, password_hash):
        try:
            with closing(self.connect()) as db, db:
                if user_id is None:
                    result = db.execute('INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)',
                                        (name, email, password_hash))
                    user_id = result.lastrowid
                else:
                    result = db.execute('''UPDATE users SET name = ?, email = ?,
                        password_hash = COALESCE(?, password_hash) WHERE id = ?''',
                                        (name, email, password_hash, user_id))
                    if not result.rowcount:
                        return None
                return self._get(db, user_id)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                raise DuplicateEmail from error
            raise

    def delete(self, user_id):
        with closing(self.connect()) as db, db:
            return bool(db.execute('DELETE FROM users WHERE id = ?', (user_id,)).rowcount)


class DynamoUsers:
    def __init__(self, table_name):
        import boto3
        from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

        self.client = boto3.client('dynamodb')
        self.table_name = table_name
        self.encode = TypeSerializer().serialize
        self.decode = TypeDeserializer().deserialize

    def _item(self, **fields):
        return {key: self.encode(value) for key, value in fields.items()}

    def _operation(self, action, **arguments):
        return {action: {'TableName': self.table_name, **arguments}}

    def _record(self, user_id):
        response = self.client.get_item(TableName=self.table_name,
                                        Key=self._item(id=f'user#{user_id}'), ConsistentRead=True)
        return response.get('Item')

    def _public(self, record):
        return {'id': int(self.decode(record['user_id'])),
                'name': self.decode(record['name']), 'email': self.decode(record['email'])}

    def health(self):
        self.client.describe_table(TableName=self.table_name)

    def list(self):
        rows = []
        pages = self.client.get_paginator('scan').paginate(
            TableName=self.table_name, ConsistentRead=True,
            FilterExpression='begins_with(id, :prefix)',
            ExpressionAttributeValues={':prefix': self.encode('user#')},
        )
        for page in pages:
            rows.extend(self._public(record) for record in page['Items'])
        return sorted(rows, key=lambda row: row['id'])

    def get(self, user_id):
        record = self._record(user_id)
        return self._public(record) if record else None

    def _reserve_email(self, email, user_id):
        return self._operation('Put', Item=self._item(id=f'email#{email}', user_id=user_id),
                               ConditionExpression='attribute_not_exists(id)')

    def _release_email(self, email, user_id):
        return self._operation('Delete', Key=self._item(id=f'email#{email}'),
                               ConditionExpression='user_id = :owner',
                               ExpressionAttributeValues={':owner': self.encode(user_id)})

    def _commit(self, operations, email_index=None):
        try:
            self.client.transact_write_items(TransactItems=operations)
            return True
        except self.client.exceptions.TransactionCanceledException as error:
            reasons = error.response.get('CancellationReasons', [])
            codes = [reason.get('Code') for reason in reasons]
            if email_index is not None and len(codes) > email_index and codes[email_index] == 'ConditionalCheckFailed':
                raise DuplicateEmail from error
            if any(code in {'ConditionalCheckFailed', 'TransactionConflict'} for code in codes):
                return False
            raise

    def save(self, user_id, name, email, password_hash):
        if user_id is None:
            counter = self.client.update_item(
                TableName=self.table_name, Key=self._item(id='counter#users'),
                UpdateExpression='ADD #counter :one', ExpressionAttributeNames={'#counter': 'value'},
                ExpressionAttributeValues={':one': self.encode(1)}, ReturnValues='UPDATED_NEW',
            )
            user_id = int(self.decode(counter['Attributes']['value']))
            operations = [self._operation('Put', Item=self._item(
                id=f'user#{user_id}', user_id=user_id, name=name, email=email, password_hash=password_hash),
                ConditionExpression='attribute_not_exists(id)'), self._reserve_email(email, user_id)]
            for _ in range(5):
                if self._commit(operations, email_index=1):
                    return {'id': user_id, 'name': name, 'email': email}
            raise RuntimeError('Could not create user after concurrent writes')

        for _ in range(5):
            current = self.get(user_id)
            if current is None:
                return None
            old_email = current['email']
            values = {':name': self.encode(name), ':email': self.encode(email), ':old': self.encode(old_email)}
            expression = 'SET #name = :name, email = :email'
            if password_hash is not None:
                expression += ', password_hash = :password'
                values[':password'] = self.encode(password_hash)
            operations = [self._operation('Update', Key=self._item(id=f'user#{user_id}'),
                                          UpdateExpression=expression, ConditionExpression='email = :old',
                                          ExpressionAttributeNames={'#name': 'name'},
                                          ExpressionAttributeValues=values)]
            changes_email = old_email != email
            if changes_email:
                operations.extend([self._release_email(old_email, user_id), self._reserve_email(email, user_id)])
            if self._commit(operations, email_index=2 if changes_email else None):
                return {'id': user_id, 'name': name, 'email': email}
        raise RuntimeError('Could not update user after concurrent writes')

    def delete(self, user_id):
        for _ in range(5):
            current = self.get(user_id)
            if current is None:
                return False
            email = current['email']
            delete = self._operation('Delete', Key=self._item(id=f'user#{user_id}'),
                                     ConditionExpression='email = :email',
                                     ExpressionAttributeValues={':email': self.encode(email)})
            if self._commit([delete, self._release_email(email, user_id)]):
                return True
        raise RuntimeError('Could not delete user after concurrent writes')


def create_storage():
    backend = os.environ.get('DB_BACKEND', 'sqlite')
    if backend == 'sqlite':
        return SqliteUsers(os.environ.get('DB_PATH', 'users.db'))
    if backend == 'dynamodb':
        return DynamoUsers(os.environ['DYNAMODB_TABLE'])
    raise ValueError(f'Unsupported DB_BACKEND: {backend}')
