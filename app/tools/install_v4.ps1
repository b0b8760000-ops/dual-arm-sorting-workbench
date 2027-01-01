# 重建 V4 的三個 Python 環境，全部放在 C:\RobotArmV4\app 內。可重複執行。
$ErrorActionPreference = 'Stop'
$App = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $App '02_網頁\5174本機控制'
# 找 Python 3.10：先問 py 啟動器，再看常見位置；每個都真的跑一次確認版本
function Test-Py([string]$exe) { if (-not $exe -or -not (Test-Path $exe)) { return $false }; try { return ((& $exe -c 'import sys;print(sys.version_info[:2]==(3,10))' 2>$null) -eq 'True') } catch { return $false } }
$seen = @()
if (Get-Command py -ErrorAction SilentlyContinue) { try { $seen += (& py -3.10 -c 'import sys;print(sys.executable)' 2>$null) } catch { } }
$seen += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'), (Join-Path $env:ProgramFiles 'Python310\python.exe'), 'C:\Python310\python.exe'
$seen += @(Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object Source)
$py = $seen | Where-Object { Test-Py $_ } | Select-Object -First 1
if (-not $py) { throw '找不到 Python 3.10，先安裝再跑一次' }
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'; $env:PIP_NO_CACHE_DIR = '1'; $env:PIP_CONFIG_FILE = 'nul'
$envs = @(
  @{ path = (Join-Path $App '.venv-web');      cmds = @(,@('-r', (Join-Path $PSScriptRoot 'requirements-web.txt'))) },
  @{ path = (Join-Path $App '.venv-vision');   cmds = @(@('torch==2.11.0','torchvision==0.26.0'), @('-r', (Join-Path $PSScriptRoot 'requirements-vision.txt'))) },
  @{ path = (Join-Path $Root '.vision-venv');  cmds = @(,@('-r', (Join-Path $Root 'robot_control_web\vision-requirements.txt'))) }
)
foreach ($e in $envs) {
  # 從別台電腦複製來的環境，檔案在但跑不起來：改名留著，重建一個
  $mine = Join-Path $e.path 'Scripts\python.exe'
  if ((Test-Path $e.path) -and -not (Test-Py $mine)) { Rename-Item -LiteralPath $e.path -NewName ((Split-Path $e.path -Leaf) + '.壞掉的-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
  if (-not (Test-Path $mine)) { & $py -m venv $e.path; if ($LASTEXITCODE) { throw "建立失敗 $($e.path)" } }
  foreach ($c in $e.cmds) { & (Join-Path $e.path 'Scripts\python.exe') -m pip install -q @c; if ($LASTEXITCODE) { throw "套件安裝失敗 $($e.path)" } }
  "完成 $($e.path)"
}

# 每個環境都裝擋牆：沒有明確指定用真設備時，打不開序列埠與攝影機
foreach ($e in $envs) {
  Copy-Item -LiteralPath (Join-Path $App 'v4\sitecustomize_v4.py') -Destination (Join-Path $e.path 'Lib\site-packages\sitecustomize.py') -Force
  "擋牆 $($e.path)"
}
