use std::{env, fs::File, io::{self, Read, Write}, ffi::c_void, thread, time::Instant};
unsafe extern "C" {
    fn gpu_create(sw:i32,sh:i32,dw:i32,dh:i32)->*mut c_void;
    fn gpu_destroy(handle:*mut c_void);
    fn gpu_run(handle:*mut c_void,input:*const u8,output:*mut u8)->i32;
}
struct Device(*mut c_void);
impl Drop for Device { fn drop(&mut self) { unsafe { gpu_destroy(self.0) } } }

fn transform(input:&[u8], output:&mut [u8], sw:usize,sh:usize,dw:usize,dh:usize,start_y:usize) {
    for (local_y,row) in output.chunks_exact_mut(dw*3).enumerate() {
        let y=local_y+start_y;
        for (x,pixel) in row.chunks_exact_mut(3).enumerate() {
            let nx=(x as f32+0.5)/dw as f32*2.0-1.0;
            let ny=(y as f32+0.5)/dh as f32*2.0-1.0;
            let radial=1.0+0.025*(nx*nx+ny*ny);
            let fx=((nx*radial*0.45+0.5)*sw as f32-0.5).max(0.0).min((sw-2) as f32);
            let fy=((ny*radial*0.45+0.5)*sh as f32-0.5).max(0.0).min((sh-2) as f32);
            let ix=fx as usize; let iy=fy as usize;
            let ax=fx-ix as f32; let ay=fy-iy as f32;
            let a=(iy*sw+ix)*3; let b=a+sw*3;
            for c in 0..3 {
                let upper=input[a+c] as f32*(1.0-ax)+input[a+3+c] as f32*ax;
                let lower=input[b+c] as f32*(1.0-ax)+input[b+3+c] as f32*ax;
                pixel[c]=(upper*(1.0-ay)+lower*ay+0.5) as u8;
            }
        }
    }
}
fn run()->Result<(),Box<dyn std::error::Error>> {
    let args:Vec<String>=env::args().collect();
    if args.len()!=10 { return Err("input output sw sh dw dh workers repeats gpu".into()); }
    let sw:usize=args[3].parse()?; let sh:usize=args[4].parse()?;
    let dw:usize=args[5].parse()?; let dh:usize=args[6].parse()?;
    let workers:usize=args[7].parse()?; let repeats:usize=args[8].parse()?;
    let gpu=args[9].parse::<u32>()?!=0; let streaming=args[1]=="-";
    if [sw,sh,dw,dh].iter().any(|&n|n<2||n>16384)||workers<1||workers>64||repeats<1 {
        return Err("invalid dimensions or worker count".into());
    }
    let mut input=vec![0u8;sw*sh*3]; let mut output=vec![0u8;dw*dh*3];
    let device=if gpu {
        let pointer=unsafe { gpu_create(sw as i32,sh as i32,dw as i32,dh as i32) };
        if pointer.is_null() { return Err("GPU initialization failed".into()); }
        Some(Device(pointer))
    }else{None};
    let mut source:Box<dyn Read>=if streaming {Box::new(io::stdin())}else{Box::new(File::open(&args[1])?)};
    if !streaming {source.read_exact(&mut input)?;}
    let mut sink=io::stdout().lock();
    let mut durations=Vec::new();
    for _ in 0..repeats {
        if streaming {source.read_exact(&mut input)?;}
        let start=Instant::now();
        if let Some(device)=&device {
            // The owned buffers remain alive through this synchronous native call.
            if unsafe {gpu_run(device.0,input.as_ptr(),output.as_mut_ptr())}!=0 {
                return Err("GPU execution failed".into());
            }
        }else{
            thread::scope(|scope| {
                let mut remaining=output.as_mut_slice();
                for worker in 0..workers {
                    let start_y=dh*worker/workers;
                    let rows=dh*(worker+1)/workers-start_y;
                    let (part,rest)=remaining.split_at_mut(rows*dw*3);
                    remaining=rest;
                    let source=&input;
                    scope.spawn(move||transform(source,part,sw,sh,dw,dh,start_y));
                }
            });
        }
        durations.push(start.elapsed().as_secs_f64()*1000.0);
        if args[2]=="-" {sink.write_all(&output)?;}
    }
    sink.flush()?;
    if args[2]!="-"&&args[2]!="none" {File::create(&args[2])?.write_all(&output)?;}
    eprintln!("BENCH {:?}",durations);
    Ok(())
}
fn main() {if let Err(error)=run(){eprintln!("{error}");std::process::exit(1);}}
