Option Explicit
' Silent background launcher for Windows (can be copied/linked into shell:startup).
' Uses relative script location and optional environment variables; no hardcoded paths.
Dim fso, shell, scriptDir, srvScript, pyExe, host, port
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
srvScript = fso.BuildPath(scriptDir, "server.py")

pyExe = shell.ExpandEnvironmentStrings("%EXAM_SHEET_PYTHONW%")
If pyExe = "%EXAM_SHEET_PYTHONW%" Or Trim(pyExe) = "" Then
  pyExe = "pythonw.exe"
End If

host = shell.ExpandEnvironmentStrings("%EXAM_SHEET_HOST%")
If host = "%EXAM_SHEET_HOST%" Or Trim(host) = "" Then
  host = "0.0.0.0"
End If

port = shell.ExpandEnvironmentStrings("%EXAM_SHEET_PORT%")
If port = "%EXAM_SHEET_PORT%" Or Trim(port) = "" Then
  port = "18765"
End If

If fso.FileExists(srvScript) Then
  shell.Run """" & pyExe & """ """ & srvScript & """ --host " & host & " --port " & port & " --quiet", 0, False
End If
