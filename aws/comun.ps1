$ErrorActionPreference = 'Stop'
$Proyecto = Split-Path -Parent $PSScriptRoot
$AwsScope = @('--profile', $Perfil, '--region', $Region, '--no-cli-pager')
$Servicios = [ordered]@{ users = 'Users'; auth = 'Auth'; orders = 'Orders'; products = 'Products' }

function Invoke-AwsCli {
    param([string[]]$Arguments)
    & aws @AwsScope @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Falló aws $($Arguments[0]) $($Arguments[1]) (código $LASTEXITCODE)." }
}

function Get-StackOutputs {
    param([string]$Stack)
    $response = Invoke-AwsCli @('cloudformation', 'describe-stacks', '--stack-name', $Stack,
        '--query', 'Stacks[0].Outputs', '--output', 'json') | ConvertFrom-Json
    $outputs = @{}
    foreach ($output in $response) { $outputs[$output.OutputKey] = $output.OutputValue }
    return $outputs
}

function Get-PublishedDigest {
    param([string]$RepositoryUri, [string]$Tag)
    $repository = $RepositoryUri.Split('/', 2)[1]
    $query = "imageIds[?imageTag=='$Tag'].imageDigest | [0]"
    $digest = Invoke-AwsCli @('ecr', 'list-images', '--repository-name', $repository,
        '--filter', 'tagStatus=TAGGED', '--query', $query, '--output', 'json') | ConvertFrom-Json
    if ($digest -match '^sha256:[a-f0-9]{64}$') { return $digest }
}
