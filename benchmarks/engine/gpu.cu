#include "transform.h"
#include <new>
#ifdef USE_HIP
#include <hip/hip_runtime.h>
#define GPU_MALLOC hipMalloc
#define GPU_FREE hipFree
#define GPU_COPY hipMemcpy
#define TO_GPU hipMemcpyHostToDevice
#define TO_CPU hipMemcpyDeviceToHost
#define GPU_SYNC hipDeviceSynchronize
#define GPU_LAST_ERROR hipGetLastError
#else
#include <cuda_runtime.h>
#define GPU_MALLOC cudaMalloc
#define GPU_FREE cudaFree
#define GPU_COPY cudaMemcpy
#define TO_GPU cudaMemcpyHostToDevice
#define TO_CPU cudaMemcpyDeviceToHost
#define GPU_SYNC cudaDeviceSynchronize
#define GPU_LAST_ERROR cudaGetLastError
#endif

struct Buffers { uint8_t *input=nullptr, *output=nullptr; int sw,sh,dw,dh; };
__global__ void transform(const uint8_t* input, uint8_t* output, int sw,int sh,int dw,int dh) {
    int x=blockIdx.x*blockDim.x+threadIdx.x, y=blockIdx.y*blockDim.y+threadIdx.y;
    if(x<dw && y<dh) pixel(input,output,sw,sh,dw,dh,x,y);
}
extern "C" void gpu_destroy(void* handle) {
    auto* b=static_cast<Buffers*>(handle);
    if(b) { (void)GPU_FREE(b->input); (void)GPU_FREE(b->output); delete b; }
}
extern "C" void* gpu_create(int sw,int sh,int dw,int dh) {
    auto* b=new (std::nothrow) Buffers{nullptr,nullptr,sw,sh,dw,dh};
    if(!b) return nullptr;
    if(GPU_MALLOC(&b->input,size_t(sw)*sh*3)!=0 ||
       GPU_MALLOC(&b->output,size_t(dw)*dh*3)!=0) { gpu_destroy(b); return nullptr; }
    return b;
}
extern "C" int gpu_run(void* handle,const uint8_t* input,uint8_t* output) {
    auto* b=static_cast<Buffers*>(handle);
    int code=GPU_COPY(b->input,input,size_t(b->sw)*b->sh*3,TO_GPU);
    if(code) return code;
    dim3 block(16,16), grid((b->dw+15)/16,(b->dh+15)/16);
    transform<<<grid,block>>>(b->input,b->output,b->sw,b->sh,b->dw,b->dh);
    if((code=GPU_LAST_ERROR())!=0 || (code=GPU_SYNC())!=0) return code;
    return GPU_COPY(output,b->output,size_t(b->dw)*b->dh*3,TO_CPU);
}
