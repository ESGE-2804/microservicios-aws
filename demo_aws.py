"""Prueba real de Fargate. Solo se ejecuta con --ejecutar y una pila ya desplegada."""

import argparse
import base64
import hashlib
import json
import secrets
import subprocess
import sys
import time
from uuid import uuid4

import demo


OUTPUT_PREFIX = {'users': 'Users', 'auth': 'Auth', 'orders': 'Orders', 'products': 'Products'}
RECORD_PREFIX = {'users': 'user', 'orders': 'order', 'products': 'product'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--perfil', required=True)
    parser.add_argument('--region', default='us-east-1')
    parser.add_argument('--proyecto', default='microservicios-lab')
    parser.add_argument('--ejecutar', action='store_true')
    parser.add_argument('--omitir-simulacion-iam', action='store_true')
    parser.add_argument('--conservar-datos', action='store_true',
                        help='Conserva los registros verificados y prueba el borrado con registros separados')
    args = parser.parse_args()
    if not args.ejecutar:
        print('Vista previa: comprobar CRUD, login, DynamoDB, reemplazo de tareas, IAM y CloudWatch.')
        return

    demo.REQUEST_TIMEOUT = 25

    stack = f'{args.proyecto}-app'

    def aws(*arguments):
        call = ['aws', '--profile', args.perfil, '--region', args.region, '--no-cli-pager',
                '--output', 'json', *arguments]
        result = subprocess.run(call, check=True, capture_output=True, encoding='utf-8')
        return json.loads(result.stdout) if result.stdout.strip() else None

    outputs = {entry['OutputKey']: entry['OutputValue'] for entry in
               aws('cloudformation', 'describe-stacks', '--stack-name', stack)['Stacks'][0]['Outputs']}
    cluster = outputs['ClusterName']
    tables = {service: outputs[f'{prefix}TableName'] for service, prefix in OUTPUT_PREFIX.items()}

    def tasks():
        found = {}
        for service, prefix in OUTPUT_PREFIX.items():
            running = aws('ecs', 'list-tasks', '--cluster', cluster, '--service-name', service)['taskArns']
            demo.check(len(running) == 1, f'{service}: se esperaba exactamente una tarea')
            task = aws('ecs', 'describe-tasks', '--cluster', cluster, '--tasks', running[0])['tasks'][0]
            demo.check(task['launchType'] == 'FARGATE' and task['lastStatus'] == 'RUNNING',
                       f'{service}: tarea fuera de Fargate o en transición')
            eni = next(item['value'] for attachment in task.get('attachments', [])
                       for item in attachment.get('details', []) if item['name'] == 'networkInterfaceId')
            network = aws('ec2', 'describe-network-interfaces', '--network-interface-ids', eni)
            ip = network['NetworkInterfaces'][0]['Association']['PublicIp']
            demo.URLS[service] = f'http://{ip}:{outputs[f"{prefix}HttpPort"]}'
            found[service] = running[0]
            print(f'{service}: {running[0].split("/")[-1]} en {demo.URLS[service]}', flush=True)
        return found

    def table_item(service, key):
        response = aws('dynamodb', 'get-item', '--table-name', tables[service], '--consistent-read',
                       '--key', json.dumps({'id': {'S': key}}))
        return response.get('Item')

    aws('ecs', 'wait', 'services-stable', '--cluster', cluster, '--services', *OUTPUT_PREFIX)
    previous = tasks()
    demo.wait_for_apis()

    token = uuid4().hex
    account = {'email': f'auth-{token}@example.test', 'password': secrets.token_urlsafe(24)}
    unknown_email = f'invalid-{token}@example.test'
    credential_key = f'credential#{account["email"]}'
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', account['password'].encode(), salt, 600000, dklen=32)
    encrypted = {'id': {'S': credential_key}, 'salt': {'B': base64.b64encode(salt).decode()},
                 'password_hash': {'B': base64.b64encode(digest).decode()}}
    aws('dynamodb', 'put-item', '--table-name', tables['auth'], '--item', json.dumps(encrypted),
        '--condition-expression', 'attribute_not_exists(id)')
    items = {}
    try:
        demo.create_and_update(items, f'users-{token}@example.test')
        demo.exercise_auth(account, unknown_email)
        attempts = aws('dynamodb', 'scan', '--table-name', tables['auth'], '--consistent-read',
                       '--filter-expression', 'email = :email', '--expression-attribute-values',
                       json.dumps({':email': {'S': unknown_email}}))['Items']
        demo.check(len(attempts) == 1 and not attempts[0]['valid']['BOOL'], 'Auth: falta el intento inválido')
        attempt_key = attempts[0]['id']['S']
        print(f'Auth: se leyó el intento {attempt_key} en {tables["auth"]}', flush=True)
        for service, (_, row) in items.items():
            key = f'{RECORD_PREFIX[service]}#{row["id"]}'
            demo.check(table_item(service, key), f'{service}: registro ausente en DynamoDB')
            print(f'{service}: se leyó {key} en {tables[service]}', flush=True)

        for service in OUTPUT_PREFIX:
            aws('ecs', 'update-service', '--cluster', cluster, '--service', service, '--force-new-deployment')
        aws('ecs', 'wait', 'services-stable', '--cluster', cluster, '--services', *OUTPUT_PREFIX)
        current = tasks()
        demo.check(all(current[service] != old for service, old in previous.items()),
                   'Al menos una tarea conservó su ARN')
        demo.wait_for_apis()
        for service, (path, row) in items.items():
            demo.check(demo.request(service, 'GET', path) == row, f'{service}: se perdió el registro')
        demo.check(table_item('auth', attempt_key) == attempts[0], 'Auth perdió el registro histórico')
        demo.check(demo.request('auth', 'POST', '/login', data=account) == {'valid': True}, 'Login tras reemplazo')
        print('Persistencia verificada después de reemplazar las cuatro tareas.', flush=True)
        if args.conservar_datos:
            disposable = {}
            demo.create_and_update(disposable, f'delete-{token}@example.test')
            demo.delete_items(disposable)
            print('Registros de la demostración conservados:',
                  {service: row['id'] for service, (_, row) in items.items()}, flush=True)
        else:
            demo.delete_items(items)
        items.clear()
    finally:
        if items:
            print('La prueba quedó incompleta. IDs de prueba pendientes de revisar:',
                  {service: row['id'] for service, (_, row) in items.items()}, file=sys.stderr)
        aws('dynamodb', 'delete-item', '--table-name', tables['auth'],
            '--key', json.dumps({'id': {'S': credential_key}}))

    if not args.omitir_simulacion_iam:
        arns = {service: aws('dynamodb', 'describe-table', '--table-name', table)['Table']['TableArn']
                for service, table in tables.items()}
        for service, prefix in OUTPUT_PREFIX.items():
            result = aws('iam', 'simulate-principal-policy', '--policy-source-arn', outputs[f'{prefix}TaskRoleArn'],
                         '--action-names', 'dynamodb:GetItem', '--resource-arns', *arns.values())
            decisions = {}
            for item in result['EvaluationResults']:
                by_resource = item.get('ResourceSpecificResults')
                if by_resource:
                    decisions.update((row['EvalResourceName'], row['EvalResourceDecision']) for row in by_resource)
                else:
                    decisions[item['EvalResourceName']] = item['EvalDecision']
            demo.check(set(decisions) == set(arns.values()) and all(
                decision == 'allowed' if arn == arns[service] else decision in ('implicitDeny', 'explicitDeny')
                for arn, decision in decisions.items()
            ), f'{service}: permisos fuera del alcance esperado')
            print(f'{service}: su rol puede consultar su tabla y recibe denegación para las otras tres.', flush=True)

    for service, prefix in OUTPUT_PREFIX.items():
        stream = f'app/{service}/{current[service].split("/")[-1]}'
        deadline = time.monotonic() + 45
        while True:
            result = aws('logs', 'get-log-events', '--log-group-name', outputs[f'{prefix}LogGroupName'],
                         '--log-stream-name', stream, '--limit', '5', '--no-paginate')
            if result['events']:
                print(f'{service}: CloudWatch recibió {len(result["events"])} eventos de la tarea nueva.', flush=True)
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f'{service}: todavía no aparecen registros en CloudWatch')
            time.sleep(3)
    print('Prueba AWS completada. Las pilas siguen activas.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(error.stderr or f'AWS CLI terminó con código {error.returncode}.', file=sys.stderr)
        sys.exit(error.returncode)
