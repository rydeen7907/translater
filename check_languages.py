"""
Check available languages in Argos Translate.
Argos Translateの利用可能な言語を確認するスクリプトです。
"""
import argostranslate.package
import argostranslate.translate
import pyttsx3
from babel import Locale

def list_available_languages():
    """
    Argos Translateで利用可能な言語をリストアップします。
    """
    try:
        # パッケージのインデックスを更新（初回はインターネット接続が必要）
        ja_locale = Locale("ja")
        print("Updating package index...")
        argostranslate.package.update_package_index()
        
        # 利用可能なパッケージを取得
        available_packages = argostranslate.package.get_available_packages()
        
        # パッケージから一意の言語マップを作成
        languages = {}
        for pkg in available_packages:
            languages[pkg.from_code] = pkg.from_name
            languages[pkg.to_code] = pkg.to_name
            
        # 言語オブジェクトを取得してソート
        sorted_languages = sorted(
            languages.items(),
            key=lambda item: item[1],
        )
        
        print("\n--- Argos Translate 利用可能言語リスト ---")
        print(f"合計: {len(languages)} 言語")
        for code, name in sorted_languages:
            # Babelから日本語名を取得, なければ英語名を表示
            japanese_name = ja_locale.languages.get(code, name)
            print(f"{japanese_name} ({code})")
        print("-----------------------------------------")

    except Exception as e:
        print(f"An error occurred: {e}")
        print("Please check your internet connection and try again.")

if __name__ == "__main__":
    list_available_languages()
