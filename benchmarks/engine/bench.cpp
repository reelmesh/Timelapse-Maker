#include "transform.h"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
extern "C" void* gpu_create(int,int,int,int);
extern "C" void gpu_destroy(void*);
extern "C" int gpu_run(void*,const uint8_t*,uint8_t*);

int main(int argc,char** argv) {
    try {
        if(argc!=10) throw std::runtime_error("input output sw sh dw dh workers repeats gpu");
        const int sw=std::stoi(argv[3]),sh=std::stoi(argv[4]),dw=std::stoi(argv[5]),dh=std::stoi(argv[6]);
        const int workers=std::stoi(argv[7]), repeats=std::stoi(argv[8]);
        const bool gpu=std::stoi(argv[9])!=0, streaming=std::string(argv[1])=="-";
        if(sw<2||sh<2||dw<2||dh<2||sw>16384||sh>16384||dw>16384||dh>16384||workers<1||workers>64||repeats<1)
            throw std::runtime_error("invalid dimensions or worker count");
        std::vector<uint8_t> input(size_t(sw)*sh*3),output(size_t(dw)*dh*3);
        std::unique_ptr<void,decltype(&gpu_destroy)> device(gpu?gpu_create(sw,sh,dw,dh):nullptr,gpu_destroy);
        if(gpu&&!device) throw std::runtime_error("GPU initialization failed");
        FILE* source=streaming?stdin:fopen(argv[1],"rb");
        if(!source) throw std::runtime_error("input open failed");
        if(!streaming) {
            if(fread(input.data(),1,input.size(),source)!=input.size()) throw std::runtime_error("truncated input");
            fclose(source);
        }
        std::vector<double> durations;
        for(int frame=0;frame<repeats;++frame) {
            if(streaming&&fread(input.data(),1,input.size(),source)!=input.size()) throw std::runtime_error("truncated stream");
            auto start=std::chrono::steady_clock::now();
            if(gpu) {
                if(gpu_run(device.get(),input.data(),output.data())!=0) throw std::runtime_error("GPU execution failed");
            } else {
                std::vector<std::thread> threads;
                for(int worker=0;worker<workers;++worker) threads.emplace_back([&,worker] {
                    for(int y=dh*worker/workers;y<dh*(worker+1)/workers;++y)
                        for(int x=0;x<dw;++x) pixel(input.data(),output.data(),sw,sh,dw,dh,x,y);
                });
                for(auto& thread:threads) thread.join();
            }
            durations.push_back(std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count());
            if(std::string(argv[2])=="-" && fwrite(output.data(),1,output.size(),stdout)!=output.size())
                throw std::runtime_error("output write failed");
        }
        if(std::string(argv[2])!="-" && std::string(argv[2])!="none") {
            FILE* dest=fopen(argv[2],"wb");
            if(!dest) throw std::runtime_error("output open failed");
            bool ok=fwrite(output.data(),1,output.size(),dest)==output.size();
            int close_code=fclose(dest);
            if(!ok||close_code) throw std::runtime_error("output write failed");
        }
        if(fflush(stdout)!=0) throw std::runtime_error("output flush failed");
        fprintf(stderr,"BENCH [");
        for(size_t i=0;i<durations.size();++i) fprintf(stderr,"%s%.6f",i?",":"",durations[i]);
        fprintf(stderr,"]\n");
    } catch(const std::exception& error) { fprintf(stderr,"%s\n",error.what()); return 1; }
}
