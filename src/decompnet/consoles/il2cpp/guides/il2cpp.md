# Unity IL2CPP (the C++ made from C#, built with Visual C++, x64)

- Write each function as `extern "C"` under the target's name (`PlayerDigTerrain__End_817180`), with the flags the
  build uses (`/O2 /GS-`). The top of each source file lists the class's fields with offsets and its methods.
- Instance methods take the object first and end with a hidden `const void *method` argument (usually passed 0).
  Declare what you call under the name the target uses, with `extern "C"`.
- A null check is `if (!x) f_...();` where that function is declared `__declspec(noreturn)`: the call then ends the
  function in the code.
- `if (!d_X) { f_...(&d_Y); d_X = true; }` at the start is IL2CPP's one-time setup: `extern bool d_X; extern void *d_Y;`
- Writes of object references are followed by a write-barrier call taking the field's address and the value.
- Declare structs with typed fields: write order differs from raw `AT()` offsets.
- Older Unity: `test byte ptr [klass+133h], 2` / `cmp dword ptr [klass+0E0h], 0` before a call is class
  initialisation: `if ((k->bits & 2) && !k->cctor_finished) init(k);`
