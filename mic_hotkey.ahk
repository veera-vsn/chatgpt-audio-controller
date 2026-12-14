#Requires AutoHotkey v2.0
#SingleInstance Force

#HotIf WinActive("ChatGPT")

+Numpad1::Send("^+d")
+NumpadEnd::Send("^+d")
NumpadEnd::Send("^+d")

#HotIf