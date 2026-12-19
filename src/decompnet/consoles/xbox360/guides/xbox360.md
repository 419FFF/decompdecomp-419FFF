# Xbox 360 (Visual C++ for PowerPC)

Only lightly touched on. There is no rebuild of the whole program, so each function is judged on its own by objdiff.

- Define each function as `extern "C"` under the name the target has (`fn_8223CB38`). Files compile as C++
  with `-O2 -GR`.
- Arguments arrive in r3, r4, ... (floats in f1, ...). `this` is r3, so a member function can be written as a
  free function taking `void *self` first, using `AT(type, self, offset)` from common.h.
- A `bool`/`char` result and an `int` result differ: look at `clrlwi`, `extsb`, `lbz`.
- `li r31,0` ... `mr r3,r31` on both paths is a result variable set before the `if`, not two `return`s.
- `cmpwi` compares a signed int, `cmplwi` a pointer or unsigned.
- `bl` then `clrlwi r11,r30,31` / `beq` around a second call with `mr r3,r31` returned is a deleting destructor:
  `destroy(self); if (flags & 1) free(self); return self;`
- A function that returns `self` only after calling something still shows `mr r3,r31` in that branch: give it a
  pointer return type.
- `lwz r11,-4(r3)` / `subf r3,r11,r3` / `b target` is a this-adjusting thunk.
- Declare what you call with the argument registers it is given: `extern "C" void fn_822A3BD0(void *);`
- `__savegprlr_N` / `__restgprlr_N` calls are the compiler's own register saving: write nothing for them.
