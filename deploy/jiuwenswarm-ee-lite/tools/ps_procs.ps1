Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ForEach-Object {
  $cmd = if ($_.CommandLine) { ($_.CommandLine -replace '\s+',' ') } else { '(no cmdline)' }
  if ($cmd.Length -gt 150) { $cmd = $cmd.Substring(0,150) }
  '{0}  parent={1}  {2}' -f $_.ProcessId, $_.ParentProcessId, $cmd
}
