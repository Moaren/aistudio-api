// ponytail: Zig's bundled mingw-w64 CRT ships cfguard/mingw_cfguard_support.c
// but not guard_dispatch.S, so the extern __guard_dispatch_icall_dummy it
// takes the address of is undefined once anything compiled with Control Flow
// Guard (the SpiderMonkey 159 static libs) pulls that object in. This is the
// same no-op dispatcher mingw-w64 defines upstream: jump to the target in %rax.
// Drop this file once Zig ships guard_dispatch.S or an llvm-mingw toolchain is used.
__asm__(
    ".text\n"
    ".globl __guard_dispatch_icall_dummy\n"
    "__guard_dispatch_icall_dummy:\n"
    "    jmp *%rax\n");
