Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
appScript = baseDir & "\SubGloss\app.py"
sh.Run "pythonw.exe """ & appScript & """", 0, False
