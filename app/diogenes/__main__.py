import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "worker":
        from diogenes.workers.run import main
        sys.exit(main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "mcp":
        from diogenes.modelserver.server import run
        sys.exit(run())
    from diogenes.gui.app import run
    sys.exit(run())
