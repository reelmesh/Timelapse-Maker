// Assessment executable: owned FFmpeg frames, bounded synchronous pipeline.
#include "transform.h"
#include <chrono>
#include <csignal>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/error.h>
#include <libavutil/opt.h>
#include <libswscale/swscale.h>
}
namespace fs=std::filesystem;
volatile std::sig_atomic_t stopped=0;
void stop(int) { stopped=1; }
int interrupted(void*) { return stopped!=0; }
void checked(int result,const char* operation) {
    if(result<0) { char error[AV_ERROR_MAX_STRING_SIZE]; av_strerror(result,error,sizeof(error));
        throw std::runtime_error(std::string(operation)+": "+error); }
}
int integer(const char* text,int minimum,int maximum) {
    size_t end=0; int value=std::stoi(text,&end);
    if(text[end]!='\0'||value<minimum||value>maximum) throw std::runtime_error("invalid numeric argument");
    return value;
}
struct Media {
    AVFormatContext *input=nullptr,*output=nullptr;
    AVCodecContext *decoder=nullptr,*encoder=nullptr;
    AVFrame *decoded=nullptr,*encoded=nullptr;
    AVPacket *packet=nullptr,*compressed=nullptr;
    SwsContext *to_rgb=nullptr,*to_yuv=nullptr;
    std::string partial;
    bool own_partial=false;
    Media()=default;
    Media(const Media&)=delete;
    Media& operator=(const Media&)=delete;
    ~Media() {
        sws_freeContext(to_rgb);sws_freeContext(to_yuv);
        av_packet_free(&packet);av_packet_free(&compressed);
        av_frame_free(&decoded);av_frame_free(&encoded);
        avcodec_free_context(&decoder);avcodec_free_context(&encoder);
        avformat_close_input(&input);
        if(output) {if(output->pb) avio_closep(&output->pb); avformat_free_context(output);}
        if(own_partial) {std::error_code ignored;fs::remove(partial,ignored);}
    }
};
int main(int argc,char** argv) {
 try {
    av_log_set_level(AV_LOG_ERROR);
    if(argc==2 && std::string(argv[1])=="--capabilities") {
        std::cout<<"FFmpeg "<<av_version_info()<<"\nlicense="<<avcodec_license()<<"\n";
        void* state=nullptr;
        while(const AVCodec* c=av_codec_iterate(&state))
            if(av_codec_is_encoder(c)) std::cout<<"encoder="<<c->name<<"\n";
        return 0;
    }
    if(argc!=7&&argc!=8) throw std::runtime_error("pattern start source_frames count output.mov workers [first-frame.rgb]");
    integer(argv[2],0,2147483647);
    int source_frames=integer(argv[3],1,10000),count=integer(argv[4],1,10000),workers=integer(argv[6],1,64);
    const int dw=1920,dh=1080;
    fs::path destination=argv[5];
    if(fs::exists(destination)||fs::exists(destination.string()+".partial.mov")) throw std::runtime_error("output already exists");
    if(argc==8 && fs::exists(argv[7])) throw std::runtime_error("RGB dump already exists");
    std::signal(SIGTERM,stop);std::signal(SIGINT,stop);
    Media m;
    m.input=avformat_alloc_context();if(!m.input) throw std::bad_alloc();
    m.input->interrupt_callback={interrupted,nullptr};
    AVDictionary* options=nullptr;
    av_dict_set(&options,"start_number",argv[2],0);av_dict_set(&options,"framerate","24",0);
    int opened=avformat_open_input(&m.input,argv[1],av_find_input_format("image2"),&options);
    av_dict_free(&options);checked(opened,"open image sequence");
    checked(avformat_find_stream_info(m.input,nullptr),"read stream information");
    const AVCodec* decoder=nullptr;
    int stream=av_find_best_stream(m.input,AVMEDIA_TYPE_VIDEO,-1,-1,&decoder,0);checked(stream,"find video");
    m.decoder=avcodec_alloc_context3(decoder);if(!m.decoder) throw std::bad_alloc();
    checked(avcodec_parameters_to_context(m.decoder,m.input->streams[stream]->codecpar),"copy decoder parameters");
    m.decoder->thread_count=2;
    checked(avcodec_open2(m.decoder,decoder,nullptr),"open decoder");
    int sw=m.decoder->width,sh=m.decoder->height;
    if(sw<2||sh<2||sw>16384||sh>16384) throw std::runtime_error("unsupported source dimensions");
    // RGB8 fixture only; dimensions do not constitute a production byte budget.
    std::vector<uint8_t> input(size_t(sw)*sh*3),output(size_t(dw)*dh*3);
    const AVCodec* encoder=avcodec_find_encoder_by_name("prores_ks");
    if(!encoder) throw std::runtime_error("required encoder unavailable: prores_ks");
    m.encoder=avcodec_alloc_context3(encoder);if(!m.encoder) throw std::bad_alloc();
    m.encoder->width=dw;m.encoder->height=dh;m.encoder->pix_fmt=AV_PIX_FMT_YUV422P10LE;
    m.encoder->time_base={1,24};m.encoder->framerate={24,1};m.encoder->thread_count=2;
    m.encoder->sample_aspect_ratio={1,1};
    m.partial=destination.string()+".partial.mov";
    checked(avformat_alloc_output_context2(&m.output,nullptr,"mov",m.partial.c_str()),"create MOV");
    m.output->interrupt_callback={interrupted,nullptr};
    if(m.output->oformat->flags&AVFMT_GLOBALHEADER) m.encoder->flags|=AV_CODEC_FLAG_GLOBAL_HEADER;
    checked(av_opt_set(m.encoder->priv_data,"profile","2",0),"set ProRes profile");
    checked(avcodec_open2(m.encoder,encoder,nullptr),"open encoder");
    AVStream* dest=avformat_new_stream(m.output,nullptr);if(!dest) throw std::bad_alloc();
    dest->time_base=m.encoder->time_base;dest->avg_frame_rate=m.encoder->framerate;
    checked(avcodec_parameters_from_context(dest->codecpar,m.encoder),"copy encoder parameters");
    checked(avio_open(&m.output->pb,m.partial.c_str(),AVIO_FLAG_WRITE),"open temporary output");m.own_partial=true;
    checked(avformat_write_header(m.output,nullptr),"write MOV header");
    m.decoded=av_frame_alloc();m.encoded=av_frame_alloc();m.packet=av_packet_alloc();m.compressed=av_packet_alloc();
    if(!m.decoded||!m.encoded||!m.packet||!m.compressed) throw std::bad_alloc();
    m.encoded->format=m.encoder->pix_fmt;m.encoded->width=dw;m.encoded->height=dh;
    checked(av_frame_get_buffer(m.encoded,32),"allocate encoder frame");
    m.to_yuv=sws_getContext(dw,dh,AV_PIX_FMT_RGB24,dw,dh,m.encoder->pix_fmt,SWS_BICUBIC,nullptr,nullptr,nullptr);
    if(!m.to_yuv) throw std::runtime_error("create output conversion");
    auto write_packets=[&]() {
        for(;;) {
            int code=avcodec_receive_packet(m.encoder,m.compressed);
            if(code==AVERROR(EAGAIN)||code==AVERROR_EOF) break;
            checked(code,"receive encoded packet");
            av_packet_rescale_ts(m.compressed,m.encoder->time_base,dest->time_base);
            m.compressed->stream_index=dest->index;
            checked(av_interleaved_write_frame(m.output,m.compressed),"write packet");av_packet_unref(m.compressed);
        }
    };
    int frames=0;double transform_ms=0;
    while(frames<count&&!stopped) {
        int code=av_read_frame(m.input,m.packet);
        checked(code,"read source packet");
        if(m.packet->stream_index!=stream) {av_packet_unref(m.packet);continue;}
        checked(avcodec_send_packet(m.decoder,m.packet),"send source packet");av_packet_unref(m.packet);
        for(;;) {
            code=avcodec_receive_frame(m.decoder,m.decoded);
            if(code==AVERROR(EAGAIN)||code==AVERROR_EOF) break;
            checked(code,"decode source frame");
            if(stopped||frames==count) {av_frame_unref(m.decoded);break;}
            if(m.decoded->width!=sw||m.decoded->height!=sh) throw std::runtime_error("source dimensions changed");
            m.to_rgb=sws_getCachedContext(m.to_rgb,sw,sh,static_cast<AVPixelFormat>(m.decoded->format),sw,sh,
                                         AV_PIX_FMT_RGB24,SWS_BICUBIC,nullptr,nullptr,nullptr);
            if(!m.to_rgb) throw std::runtime_error("create input conversion");
            uint8_t* rgb_planes[]={input.data(),nullptr,nullptr,nullptr};int rgb_strides[]={sw*3,0,0,0};
            if(sws_scale(m.to_rgb,m.decoded->data,m.decoded->linesize,0,sh,rgb_planes,rgb_strides)!=sh)
                throw std::runtime_error("incomplete input conversion");
            av_frame_unref(m.decoded);
            auto begin=std::chrono::steady_clock::now();
            std::vector<std::thread> threads;
            for(int worker=0;worker<workers;++worker) threads.emplace_back([&,worker] {
                for(int y=dh*worker/workers;y<dh*(worker+1)/workers;++y)
                    for(int x=0;x<dw;++x) pixel(input.data(),output.data(),sw,sh,dw,dh,x,y);
            });
            for(auto& t:threads)t.join();
            transform_ms+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-begin).count();
            if(stopped) break;
            if(frames==0&&argc==8) {std::ofstream dump(argv[7],std::ios::binary);dump.write(reinterpret_cast<char*>(output.data()),output.size());dump.close();if(!dump)throw std::runtime_error("RGB dump failed");}
            checked(av_frame_make_writable(m.encoded),"reuse encoder frame");
            const uint8_t* planes[]={output.data(),nullptr,nullptr,nullptr};int strides[]={dw*3,0,0,0};
            if(sws_scale(m.to_yuv,planes,strides,0,dh,m.encoded->data,m.encoded->linesize)!=dh)
                throw std::runtime_error("incomplete output conversion");
            m.encoded->pts=frames++;
            checked(avcodec_send_frame(m.encoder,m.encoded),"send encoder frame");write_packets();
        }
        if(frames>0 && frames%source_frames==0 && frames<count && !stopped) {
            checked(av_seek_frame(m.input,stream,0,AVSEEK_FLAG_BACKWARD),"rewind selected sequence");
            avcodec_flush_buffers(m.decoder);
        }
    }
    if(stopped) throw std::runtime_error("cancelled");
    checked(avcodec_send_frame(m.encoder,nullptr),"flush encoder");write_packets();
    checked(av_write_trailer(m.output),"finish MOV");
    checked(avio_closep(&m.output->pb),"close MOV");
    if(stopped) throw std::runtime_error("cancelled");
    fs::create_hard_link(m.partial,destination);
    fs::remove(m.partial);m.own_partial=false;
    std::cerr<<"DIRECT frames="<<frames<<" transform_ms="<<transform_ms<<"\n";
    return 0;
 } catch(const std::exception& e) {std::cerr<<e.what()<<"\n";return stopped?130:1;}
}
