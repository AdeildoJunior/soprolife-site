# Instala o extrator num ambiente isolado (.venv nesta pasta). Requer Python 3.10+ (python.org ou Microsoft Store).
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
.\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
Write-Host 'Pronto. Uso: .\.venv\Scripts\python.exe extract.py --listar-backups'
Write-Host '            .\.venv\Scripts\python.exe extract.py --backup "<pasta do backup>" --saida "$env:USERPROFILE\Documents\historico-whatsapp.json"'
