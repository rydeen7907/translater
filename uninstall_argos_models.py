import argostranslate.package

def uninstall_if_exists(from_code, to_code):
    try:
        # get_package_by_codes は存在しないため、インストール済みパッケージから検索します
        pkg_to_uninstall = None
        installed_packages = argostranslate.package.get_installed_packages()
        for p in installed_packages:
            if p.from_code == from_code and p.to_code == to_code:
                pkg_to_uninstall = p
                break

        if pkg_to_uninstall:
            print(f"Uninstalling {from_code} -> {to_code}...")
            # 正しい関数名 `uninstall` を使用します
            argostranslate.package.uninstall(pkg_to_uninstall)
            print(f"Successfully uninstalled {from_code} -> {to_code}.")
        else:
            print(f"Model {from_code} -> {to_code} not found, skipping uninstallation.")
    except Exception as e:
        print(f"Error uninstalling {from_code} -> {to_code}: {e}")

uninstall_if_exists('en', 'zh')
uninstall_if_exists('zh', 'en')
uninstall_if_exists('en', 'zt')
uninstall_if_exists('zt', 'en')
