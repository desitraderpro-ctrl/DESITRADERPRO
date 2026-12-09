import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if len(sys.argv) == 3 and sys.argv[1] == "--self-check":
        from desitraderpro.diagnostics import run

        raise SystemExit(run(sys.argv[2]))
    from desitraderpro.desktop import main

    main()
