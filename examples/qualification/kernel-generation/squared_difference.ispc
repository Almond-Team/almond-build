export void squared_difference(uniform unsigned int left[], uniform unsigned int right[],
                               uniform unsigned int output[], uniform int count) {
    foreach (i = 0 ... count) {
        unsigned int delta = left[i] - right[i];
        output[i] = delta * delta;
    }
}
