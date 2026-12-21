def fields(b):
    def num():
        nonlocal i
        n = 0
        for k in range(10):
            x = b[i]
            i += 1
            n |= (x & 127) << (7 * k)
            if x < 128:
                return n
        raise ValueError

    i = 0
    while i < len(b):
        t = num()
        f = t >> 3
        w = t & 7
        if w == 0:
            yield f, num()
            continue
        if w == 1:
            i += 8
            continue
        if w == 5:
            i += 4
            continue
        if w != 2:
            raise ValueError
        n = num()
        if i + n > len(b):
            raise ValueError
        yield f, b[i : i + n]
        i += n
