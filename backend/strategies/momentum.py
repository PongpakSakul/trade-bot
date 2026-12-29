def qualifies(volume, buys, sells):
    return volume >= 10000 and buys + sells >= 50 and buys / sells >= 1.5
