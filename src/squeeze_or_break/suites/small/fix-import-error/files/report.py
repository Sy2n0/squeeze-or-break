from textutil import format_money, pad_right

SALES = [("north", 1234567), ("south", 98000), ("east", -1500), ("west", 0)]


def main() -> None:
    for region, cents in SALES:
        print(pad_right(region, 8) + format_money(cents))


if __name__ == "__main__":
    main()
