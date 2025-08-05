"""
Check available themes in ttkthemes.
ttkthemesで利用可能なテーマを確認するスクリプトです。
"""
import tkinter as tk
from tkinter import ttk
from ttkthemes import ThemedTk

root = ThemedTk()

avaliable_themes = root.get_themes()

print("利用可能なテーマ")
for theme in avaliable_themes:
    print(f"- {theme}")
    
root.destroy()