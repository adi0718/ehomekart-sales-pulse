' Generic zero-window launcher for Windows Scheduled Tasks.
' Usage: wscript.exe run_hidden.vbs "<command line>"
If WScript.Arguments.Count >= 1 Then
    Set WshShell = CreateObject("WScript.Shell")
    WshShell.Run WScript.Arguments(0), 0, False
End If
