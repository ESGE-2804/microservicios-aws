[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Perfil,
    [string]$Region = 'us-east-1',
    [ValidatePattern('^[a-z][a-z0-9-]{2,29}$')][string]$ProyectoAws = 'microservicios-lab',
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$')][string]$Etiqueta,
    [switch]$Ejecutar
)

. "$PSScriptRoot/comun.ps1"
$stack = "$ProyectoAws-ecr"
if (-not $Ejecutar) {
    Write-Host "Vista previa: construir 4 imágenes Linux amd64 y publicar la etiqueta $Etiqueta en $stack ($Region)."
    return
}

Get-Command aws, docker -ErrorAction Stop | Out-Null
foreach ($service in $Servicios.Keys) {
    $local = "${ProyectoAws}/${service}:$Etiqueta"
    & docker buildx build --platform linux/amd64 --provenance=false --load --tag $local (Join-Path $Proyecto $service)
    if ($LASTEXITCODE -ne 0) { throw "No se pudo construir $local." }
}

Invoke-AwsCli @('cloudformation','deploy','--stack-name',$stack,'--template-file',
    (Join-Path $PSScriptRoot 'ecr.json'),'--no-fail-on-empty-changeset')
$outputs = Get-StackOutputs $stack
$registry = ($outputs['UsersRepositoryUri'] -split '/', 2)[0]
$password = Invoke-AwsCli @('ecr', 'get-login-password')
$password | & docker login --username AWS --password-stdin $registry
if ($LASTEXITCODE -ne 0) { throw 'Docker no pudo autenticarse en ECR.' }
$password = $null

foreach ($service in $Servicios.Keys) {
    $local = "${ProyectoAws}/${service}:$Etiqueta"
    $uri = $outputs["$($Servicios[$service])RepositoryUri"]
    $remote = "${uri}:$Etiqueta"
    $digest = Get-PublishedDigest $uri $Etiqueta
    if ($digest) {
        $manifest = Invoke-AwsCli @('ecr','batch-get-image','--repository-name',$uri.Split('/', 2)[1],
            '--image-ids',"imageTag=$Etiqueta",'--query','images[0].imageManifest','--output','text') | ConvertFrom-Json
        $localId = & docker image inspect --format '{{.Id}}' $local
        if ($LASTEXITCODE -ne 0 -or $localId -ne $manifest.config.digest) {
            throw "La etiqueta inmutable $remote ya apunta a una imagen distinta. Usa una etiqueta nueva."
        }
    } else {
        & docker tag $local $remote
        if ($LASTEXITCODE -ne 0) { throw "No se pudo etiquetar $local." }
        & docker push $remote
        if ($LASTEXITCODE -ne 0) { throw "No se pudo publicar $remote." }
        $digest = Get-PublishedDigest $uri $Etiqueta
        if (-not $digest) { throw "ECR no confirmó la etiqueta $remote." }
    }
    Write-Host "Verificada ${uri}@$digest"
}
