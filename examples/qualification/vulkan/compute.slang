import workload_math;

[[vk::binding(0, 0)]] StructuredBuffer<uint> input_data;
[[vk::binding(1, 0)]] RWStructuredBuffer<uint> output_data;

[shader("compute")]
[numthreads(64, 1, 1)]
void main(uint3 id : SV_DispatchThreadID)
{
    if (id.x < 257)
        output_data[id.x] = multiply_add(input_data[id.x]);
}
