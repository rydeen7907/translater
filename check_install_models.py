"""
インストール済みのArgos Translateモデルを確認するスクリプト
"""
import argostranslate.package

installed_packages = argostranslate.package.get_installed_packages()
if installed_packages:
    print("Installed Argos Translate models:")
    for p in installed_packages:
        print(f"  {p.from_code} -> {p.to_code}")
else:
    print("No Argos Translate models installed.")
