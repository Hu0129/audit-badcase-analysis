Option Explicit

Dim shell, fso, scriptPath, command, result
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

scriptPath = fso.BuildPath(fso.GetParentFolderName(WScript.ScriptFullName), "configure-cache-token.ps1")
command = "powershell.exe -NoLogo -NoProfile -STA -WindowStyle Hidden -File """ & scriptPath & """"
result = shell.Run(command, 0, True)
If result <> 0 Then
    MsgBox "The token dialog could not start. Check whether PowerShell scripts are restricted by Windows policy.", vbExclamation, "Cache token setup"
End If
