# Cuatro microservicios con SQLite y DynamoDB

El proyecto reutiliza las APIs de la actividad anterior. Cada servicio conserva sus rutas, puerto y esquema SQLite. La misma imagen usa SQLite en Docker Compose y DynamoDB en ECS Fargate.

| API | Lenguaje | Puerto HTTP | Archivo SQLite | Tabla DynamoDB por defecto |
| --- | --- | ---: | --- | --- |
| Users | Python / Flask | 8000 | `users.db` | `microservicios-lab-app-users` |
| Auth | Java / HttpServer | 8001 | `auth.db` | `microservicios-lab-app-auth` |
| Orders | Go / net/http | 8002 | `orders.db` | `microservicios-lab-app-orders` |
| Products | JavaScript / Node.js | 8003 | `products.db` | `microservicios-lab-app-products` |

## Prueba local

Con Docker Desktop iniciado en modo de contenedores Linux, ejecuta estos comandos desde la raíz. La compilación inicial descarga imágenes base y dependencias. Compose publica los puertos en `127.0.0.1` y monta un volumen independiente en `/data` para cada servicio.

```powershell
docker compose up -d --build
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/health
python demo.py
```

`demo.py` requiere Python 3.10 o posterior. Comprueba las respuestas JSON, el CRUD, el login y los registros de cada SQLite después de recrear los contenedores. Las pruebas eliminan los registros CRUD que crean y conservan los intentos de login como evidencia. `docker compose down` detiene los servicios y conserva los volúmenes.

La preparación verificó las cuatro APIs con SQLite y DynamoDB Local. La prueba con Docker Desktop y Compose también pasó en Windows, incluida la recreación de los cuatro contenedores, el acceso a los volúmenes y la persistencia de los registros. Ambas plantillas pasaron la validación de CloudFormation.

### Contrato HTTP

| API | Método y ruta | Entrada |
| --- | --- | --- |
| Todas | `GET /health` | — |
| Users | `POST /users` | `name`, `email`, `password` |
| Users | `GET /users`, `GET /users/{id}` | — |
| Users | `PUT /users/{id}` | `name`, `email`, `password` opcional |
| Users | `DELETE /users/{id}` | — |
| Auth | `POST /login` | `email`, `password` |
| Orders | `POST /orders` | `customer`, `description` |
| Orders | `GET /orders`, `GET /orders/{id}` | — |
| Orders | `PATCH /orders/{id}` | `status` |
| Orders | `DELETE /orders/{id}` | — |
| Products | `POST /products`, `PUT /products/{id}` | `name`, `description`, `price`, `stock` |
| Products | `GET /products`, `GET /products/{id}` | — |
| Products | `DELETE /products/{id}` | — |

Las altas conservan el HTTP 201 y los IDs numéricos. Users mantiene el HTTP 409 para correos duplicados y excluye el hash de sus respuestas. Orders empieza en `pending` y admite `pending`, `processing`, `shipped` y `cancelled`. Products almacena el precio en centavos. Auth conserva el flujo original de login y el historial de intentos. Las cuentas creadas con Users pertenecen a su propia base.

### Selección del almacenamiento

| Variable | Docker Compose | Fargate |
| --- | --- | --- |
| `DB_BACKEND` | `sqlite` | `dynamodb` |
| `DB_PATH` | `/data/<servicio>.db` | — |
| `DYNAMODB_TABLE` | — | Tabla del servicio, asignada por CloudFormation |
| `AWS_REGION` | — | Región de la pila |
| `PORT` | `8000` a `8003` | El mismo puerto de cada servicio |

Las cuatro tablas usan la clave de partición de texto `id` y capacidad bajo demanda. Users usa `user#<id>` para registros y `email#<correo>` para reservar correos mediante transacciones. Orders y Products usan `order#<id>` y `product#<id>`. Las tres APIs CRUD usan contadores atómicos para conservar IDs numéricos. Auth usa `credential#<correo>` para el hash PBKDF2 con sal y `attempt#<uuid>` para el historial. Los listados leen todas las páginas de DynamoDB. Los datos de SQLite permanecen en sus volúmenes. DynamoDB arranca con tablas vacías.

## Despliegue en AWS cuando se autorice

`aws/ecr.json` configura cuatro repositorios privados de ECR con etiquetas inmutables. `aws/fargate.json` configura un clúster ECS, cuatro definiciones de tarea Linux amd64 y cuatro servicios Fargate independientes, una tarea por servicio. Cada rol de aplicación está limitado a su tabla. Un rol de ejecución permite descargar imágenes y escribir registros. CloudWatch conserva los registros durante tres días. [Red de Fargate](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html) · [Roles de ECS](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-iam-role-overview.html) · [Tablas en CloudFormation](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-dynamodb-table.html)

El laboratorio usa una VPC con dos subredes públicas y una IPv4 pública por tarea. Los grupos de seguridad admiten el puerto HTTP de cada API desde el CIDR indicado. Usa la IPv4 pública del equipo que graba o prueba con máscara `/32`. Usa datos ficticios en HTTP. Las IP pueden cambiar al reemplazar las tareas. Las tareas, IPv4 públicas, almacenamiento y uso de ECR, DynamoDB y CloudWatch pueden generar cargos. [Precios de Fargate](https://aws.amazon.com/fargate/pricing/) · [Precios de VPC](https://aws.amazon.com/vpc/pricing/)

Necesitas AWS CLI v2 autenticada en el perfil de la cuenta autorizada, Docker con Buildx y permisos de aprovisionamiento en CloudFormation, IAM, ECR, ECS, EC2/VPC, DynamoDB y CloudWatch Logs. La cuenta que prueba requiere permisos de lectura sobre los recursos, escritura de datos de prueba en DynamoDB y `ecs:UpdateService` para el reemplazo. `iam:SimulatePrincipalPolicy` permite verificar el alcance de los roles desde el script.

### Vista previa sin conectarse a AWS

```powershell
$perfil = 'ESGE'
$region = 'us-east-1'
$etiqueta = 'lab-v1'
$cidr = '203.0.113.10/32' # Sustituir por la IP pública de salida antes de ejecutar.

./aws/publicar-imagenes.ps1 -Perfil $perfil -Region $region -Etiqueta $etiqueta
./aws/desplegar-servicios.ps1 -Perfil $perfil -Region $region -Etiqueta $etiqueta -Cidr $cidr
python demo_aws.py --perfil $perfil --region $region
```

### Publicar, desplegar y verificar

Cuando vayas a desplegar, ajusta `$cidr` al equipo desde el que probarás. Usa una etiqueta nueva si cambió el código. Los comandos de esta sección modifican recursos en AWS.

```powershell
aws sts get-caller-identity --profile $perfil --region $region
./aws/publicar-imagenes.ps1 -Perfil $perfil -Region $region -Etiqueta $etiqueta -Ejecutar
./aws/desplegar-servicios.ps1 -Perfil $perfil -Region $region -Etiqueta $etiqueta -Cidr $cidr -Ejecutar
python demo_aws.py --perfil $perfil --region $region --ejecutar
```

El primer script construye las cuatro imágenes, prepara ECR, autentica a Docker y verifica los digests publicados. El segundo fija esos digests en las definiciones de tarea. El tercero consulta las IP públicas, genera una cuenta ficticia de Auth, prueba el CRUD y el login, lee registros de las cuatro tablas y reemplaza las cuatro tareas. Compara sus identificadores y vuelve a verificar los datos. También consulta CloudWatch y simula el acceso de cada rol a su tabla y a las otras tres. Al terminar elimina los registros CRUD y la credencial temporal. Si el operador carece de permiso para simular IAM, `--omitir-simulacion-iam` permite continuar y deja pendiente esa comprobación.

Para usar otro nombre de laboratorio, pasa el mismo valor en `-ProyectoAws` para los scripts PowerShell y `--proyecto` para `demo_aws.py`.

Para conservar registros de muestra tras la comprobación, agrega `--conservar-datos` a `demo_aws.py`. El script prueba el borrado con registros separados y retira la credencial de prueba de Auth.

### Pausar y reanudar los servicios

Ejecuta `desplegar-servicios.ps1` con la misma etiqueta y `-TareasPorServicio 0 -Ejecutar` para detener las tareas y conservar las tablas, imágenes y registros. Cambia el valor a `1` para reanudar. Tras reanudar, consulta las nuevas IP públicas de las tareas.

### Eliminar recursos tras la demostración

La limpieza borra ambas pilas, incluidos los servicios, tablas con sus datos, registros e imágenes de ECR. Confirma la cuenta y región antes de usar `-Ejecutar`.

```powershell
./aws/eliminar-recursos.ps1 -Perfil $perfil -Region $region           # Vista previa
./aws/eliminar-recursos.ps1 -Perfil $perfil -Region $region -Ejecutar # Borrado real
```

## Entrega y grabación

Publica en el repositorio público el código, los cuatro Dockerfiles, las dependencias, `docker-compose.yml`, `aws/`, los scripts de prueba y este README. Conserva `.gitignore` y usa perfiles locales para la autenticación de AWS.

1. Graba `docker compose ps` y `python demo.py`. Muestra los cuatro puertos, las respuestas JSON y la recreación de los contenedores.
2. Graba la publicación y verificación de las cuatro imágenes. Muestra las etiquetas en ECR.
3. Muestra el clúster, los cuatro servicios y las tareas Fargate con sus puertos. Muestra las cuatro tablas de DynamoDB y el rol de una tarea en IAM.
4. Ejecuta `demo_aws.py` y muestra los resultados de salud, CRUD, login, lectura de registros, reemplazo de tareas, persistencia y CloudWatch.
5. Tras guardar la evidencia, elimina ambas pilas y verifica que finalizó la eliminación.

Referencia de la actividad. [Tutorial de Joan Amengual sobre contenedores en AWS](https://www.youtube.com/watch?v=iZC_8Jo2P70&t=1903s).
