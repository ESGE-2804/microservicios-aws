[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Perfil,
    [string]$Region = 'us-east-1',
    [ValidatePattern('^[a-z][a-z0-9-]{2,29}$')][string]$ProyectoAws = 'microservicios-lab',
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$')][string]$Etiqueta,
    [Parameter(Mandatory)][ValidatePattern('^(?:[0-9]{1,3}\.){3}[0-9]{1,3}/(?:[1-9]|[12][0-9]|3[0-2])$')][string]$Cidr,
    [ValidateSet(0,1)][int]$TareasPorServicio = 1,
    [switch]$Ejecutar
)

. "$PSScriptRoot/comun.ps1"
$ip = ($Cidr -split '/', 2)[0]
if (@($ip.Split('.') | Where-Object { [int]$_ -gt 255 -or $_ -ne ([int]$_).ToString() }).Count) {
    throw 'Escribe un CIDR IPv4 en notación decimal canónica, como 203.0.113.10/32.'
}
$stack = "$ProyectoAws-app"
if (-not $Ejecutar) {
    Write-Host "Vista previa: configurar 4 servicios Fargate ($TareasPorServicio tarea por servicio) y 4 tablas DynamoDB en $stack ($Region), con entrada desde $Cidr. Etiqueta $Etiqueta."
    return
}

$outputs = Get-StackOutputs "$ProyectoAws-ecr"
$overrides = @("AllowedCidr=$Cidr", "TasksPerService=$TareasPorServicio")
foreach ($service in $Servicios.Keys) {
    $key = $Servicios[$service]
    $uri = $outputs["${key}RepositoryUri"]
    if (-not $uri) { throw "No se encontró el repositorio de $service." }
    $digest = Get-PublishedDigest $uri $Etiqueta
    if (-not $digest) { throw "Falta la etiqueta $Etiqueta en $uri." }
    $overrides += "${key}Image=${uri}@$digest"
}

Invoke-AwsCli (@('cloudformation','deploy','--stack-name',$stack,'--template-file',
    (Join-Path $PSScriptRoot 'fargate.json'),'--no-fail-on-empty-changeset','--capabilities','CAPABILITY_IAM',
    '--parameter-overrides') + $overrides)
Invoke-AwsCli (@('ecs','wait','services-stable','--cluster',$stack,'--services') + @($Servicios.Keys))
Write-Host 'Servicios estables. Consulta el README para probar las APIs y la persistencia.'
