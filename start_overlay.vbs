Option Explicit
Dim fso, shell, scriptDir, pythonwPath, batPath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = scriptDir
pythonwPath = fso.BuildPath(scriptDir, ".venv\Scripts\pythonw.exe")
batPath = fso.BuildPath(scriptDir, "start.bat")
If fso.FileExists(pythonwPath) Then
    shell.Run """" & pythonwPath & """ -m backend.overlay", 0, False
ElseIf fso.FileExists(batPath) Then
    shell.Run """" & batPath & """", 1, False
End If
