"""Entry point for the self-contained CLI shipped in desktop resources."""
import importlib.machinery
import os
import ssl
import sys

# Where Linux distributions keep their CA bundle: Debian/Ubuntu/Arch, Fedora/RHEL, openSUSE, RHEL 7, Alpine/Omarchy.
LINUX_CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem",
                  "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def _activate_core_overlay():
    """Allow hot core updates (`UMIVO_CORE_OVERLAY`) to override frozen/bundled `umivo` modules safely."""
    overlay = os.environ.get("UMIVO_CORE_OVERLAY", "").strip()
    if not overlay:
        return
    overlay = os.path.abspath(overlay)
    if not os.path.isfile(os.path.join(overlay, "umivo", "__init__.py")):
        return
    if any(getattr(finder, "_umivo_core_overlay", None) == overlay for finder in sys.meta_path):
        return
    if overlay not in sys.path:
        sys.path.insert(0, overlay)

    class _UmivoOverlayFinder:
        _umivo_core_overlay = overlay

        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname != "umivo" and not fullname.startswith("umivo."):
                return None
            return importlib.machinery.PathFinder.find_spec(
                fullname, [overlay] if path is None else path, target
            )

    sys.meta_path.insert(0, _UmivoOverlayFinder())


_activate_core_overlay()


def system_ca_file():
    """The system CA file for the bundled OpenSSL when its built-in paths do not fit this machine, else None."""
    if "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return None
    if sys.platform == "darwin":
        # The bundled OpenSSL can point at the build machine's Homebrew CA path, even on Macs without Homebrew.
        candidates = ("/etc/ssl/cert.pem",)
    elif sys.platform.startswith("linux"):
        # The bundled OpenSSL looks under the build machine's /usr/lib/ssl, which many distributions do not have.
        # A missing path is reported as None, so a machine where the defaults work is left alone.
        defaults = ssl.get_default_verify_paths()
        if defaults.cafile or defaults.capath:
            return None
        candidates = LINUX_CA_FILES
    else:
        return None
    return next((path for path in candidates if os.path.isfile(path)), None)


if sys.argv[1:2] == ["__terminal__"]:
    from umivo.terminal_child import main
    main()
elif sys.argv[1:2] == ["__sandbox_exec__"]:
    from umivo.sandbox._linux_exec import main
    raise SystemExit(main())
else:
    ca_file = system_ca_file()
    if ca_file:
        os.environ["SSL_CERT_FILE"] = ca_file
    if sys.argv[1:2] == ["__acp_mcp__"]:              # a session MCP worker of `umivo acp` (acp_mcp.Slot)
        from umivo.acp_mcp import main
        main()
    else:
        from umivo.cli import main
        raise SystemExit(main())
