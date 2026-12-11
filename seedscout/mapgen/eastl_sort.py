"""The sort algorithm the game uses when ordering start-position data: EASTL quick_sort (introsort),
element-generic.

  quick_sort(first,last): if n: quick_sort_impl(first,last, 2*floor(log2 n)); if n > 28: insertion_sort(first,
     first+28) + insertion_sort_simple(first+28, last) else insertion_sort(first,last)
  quick_sort_impl: while n > 28 and count > 0: pivot = COPY of median(*first, *(first+n/2), *(last-1));
     pos = get_partition(first,last,pivot); quick_sort_impl(pos,last,--count); last = pos.
     if count == 0: partial_sort(first,last,last) (make_heap + sort_heap).
`compare(a, b)` is the strict "a goes before b" predicate. Elements are arbitrary Python objects; the list is
sorted in place. The result order equals the game's for equal keys too (introsort is not stable).
EASTL is (C) Electronic Arts Inc., BSD-3-Clause; this is an independent re-implementation of its algorithm.
"""

K_LIMIT = 28


def _log2(n):
    r = 0
    while n > 1:
        n >>= 1
        r += 1
    return r


def insertion_sort(a, first, last, cmp):
    if first == last:
        return
    for s in range(first + 1, last):
        temp = a[s]
        nxt = s
        cur = s - 1
        while nxt != first and cmp(temp, a[cur]):
            a[nxt] = a[cur]
            nxt -= 1
            cur -= 1
        a[nxt] = temp


def insertion_sort_simple(a, first, last, cmp):
    for cur in range(first, last):
        temp = a[cur]
        end = cur
        prev = cur - 1
        while cmp(temp, a[prev]):          # unguarded: relies on a smaller element before `first`
            a[end] = a[prev]
            end -= 1
            prev -= 1
        a[end] = temp


def median(x, y, z, cmp):
    if cmp(x, y):
        if cmp(y, z):
            return y
        if cmp(x, z):
            return z
        return x
    if cmp(x, z):
        return x
    if cmp(y, z):
        return z
    return y


def get_partition(a, first, last, pivot, cmp):
    while True:
        while cmp(a[first], pivot):
            first += 1
        last -= 1
        while cmp(pivot, a[last]):
            last -= 1
        if first >= last:
            return first
        a[first], a[last] = a[last], a[first]
        first += 1


def promote_heap(a, first, top, pos, value, cmp):
    parent = (pos - 1) >> 1
    while pos > top and cmp(a[first + parent], value):
        a[first + pos] = a[first + parent]
        pos = parent
        parent = (pos - 1) >> 1
    a[first + pos] = value


def adjust_heap(a, first, top, size, pos, value, cmp):
    child = 2 * pos + 2
    while child < size:
        if cmp(a[first + child], a[first + child - 1]):
            child -= 1
        a[first + pos] = a[first + child]
        pos = child
        child = 2 * child + 2
    if child == size:
        a[first + pos] = a[first + child - 1]
        pos = child - 1
    promote_heap(a, first, top, pos, value, cmp)


def make_heap(a, first, last, cmp):
    size = last - first
    if size >= 2:
        parent = ((size - 2) >> 1) + 1
        while True:
            parent -= 1
            temp = a[first + parent]
            adjust_heap(a, first, parent, size, parent, temp, cmp)
            if parent == 0:
                break


def sort_heap(a, first, last, cmp):
    while last - first > 1:
        bottom = a[last - 1]
        a[last - 1] = a[first]
        adjust_heap(a, first, 0, last - first - 1, 0, bottom, cmp)
        last -= 1


def partial_sort(a, first, middle, last, cmp):
    make_heap(a, first, middle, cmp)
    for i in range(middle, last):
        if cmp(a[i], a[first]):
            temp = a[i]
            a[i] = a[first]
            adjust_heap(a, first, 0, middle - first, 0, temp, cmp)
    sort_heap(a, first, middle, cmp)


def quick_sort_impl(a, first, last, count, cmp):
    while last - first > K_LIMIT and count > 0:
        pivot = median(a[first], a[first + (last - first) // 2], a[last - 1], cmp)
        pos = get_partition(a, first, last, pivot, cmp)
        count -= 1
        quick_sort_impl(a, pos, last, count, cmp)
        last = pos
    if count == 0:
        partial_sort(a, first, last, last, cmp)


def quick_sort(a, cmp, first=0, last=None):
    if last is None:
        last = len(a)
    if first == last:
        return a
    n = last - first
    quick_sort_impl(a, first, last, 2 * _log2(n), cmp)
    if n > K_LIMIT:
        insertion_sort(a, first, first + K_LIMIT, cmp)
        insertion_sort_simple(a, first + K_LIMIT, last, cmp)
    else:
        insertion_sort(a, first, last, cmp)
    return a
