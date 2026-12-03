Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ForEach-Object {
  "PID=$($_.ProcessId) PPID=$($_.ParentProcessId)"
  $_.CommandLine
  ""
}
