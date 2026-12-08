import sys

from slap2_utils.dataviewer.launcher import _main


def main():
    sys.exit(_main(sys.argv[1:]))


if __name__ == "__main__":
    main()
