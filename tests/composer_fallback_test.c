#include <dlfcn.h>
#include <errno.h>
int main(void) {
    int (*is)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmIsMaster");
    void (*set_error)(int) = (void (*)(int))dlsym(RTLD_DEFAULT, "test_auth_errno");
    if (!is || !set_error) return 1;
    set_error(EINVAL);
    if (is(3) != 1 || errno != EINVAL) return 2;
    set_error(EACCES);
    if (is(3) != 0 || errno != EACCES) return 3;
    set_error(EIO);
    if (is(3) != 0 || errno != EIO) return 4;
    return 0;
}
