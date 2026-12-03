[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Perfil,
    [string]$Region = 'us-east-1',
    [ValidatePattern('^[a-z][a-z0-9-]{2,29}$')][string]$ProyectoAws = 'microservicios-lab',
    [switch]$Ejecutar
)

. "$PSScriptRoot/comun.ps1"
if (-not $Ejecutar) {
    Write-Host "Vista previa: eliminar $ProyectoAws-app y $ProyectoAws-ecr en $Region, con sus tablas, registros e imágenes."
    return
}

foreach ($stack in @("$ProyectoAws-app", "$ProyectoAws-ecr")) {
    Invoke-AwsCli @('cloudformation','delete-stack','--stack-name',$stack)
    Invoke-AwsCli @('cloudformation','wait','stack-delete-complete','--stack-name',$stack)
    Write-Host "Eliminada la pila $stack."
}
