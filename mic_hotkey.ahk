#Requires AutoHotkey v2.0
#SingleInstance Force

#HotIf WinActive("ChatGPT")

+1::Send("^+d")
+Numpad1::Send("^+d")
+NumpadEnd::Send("^+d")
NumpadEnd::Send("^+d")

#HotIf